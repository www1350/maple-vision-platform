"use strict";
const el = (id) => document.getElementById(id);
const text = (id, value) => { el(id).textContent = value; };
const show = (id, visible) => el(id).classList.toggle("hidden", !visible);
const pretty = (value) => JSON.stringify(value, null, 2);
const names = {
  assassin:"标飞", dragon_knight:"龙骑士", cleric:"牧师", archer:"弓箭手",
  fire_poison:"火毒（合成）", ice_lightning:"冰雷（合成）", bandit:"刀飞", blood_knight:"血骑士（合成）", builtin:"内置两图", pixel:"像素基线",
  "three-map-fixture":"外部三图", "lifecycle-model":"已验收的混合模型",
  "branch-grove":"林地岔路", "grove-shortcut":"直达遗迹", standard:"逐图战斗、拾取、对话", "talk-then-clear":"先对话再清场", "three-map-visits":"三图访问",
  "dead-forest-drill":"死亡之林双图演练（合成）", "dead-forest-hunt":"两图各击败一只怪物",
  cms_dead_forest:"死亡之林", dead_forest_1:"死亡之林Ⅰ", dead_forest_2:"死亡之林Ⅱ",
  cms_east_hill:"射手村东部", branch_fixture:"分支路线样例", henesys:"射手村", east_hill:"射手村东部小山",
  east_grass:"射手村东部草丛", east_forest:"射手村东部树林", mushroom_forest:"青蘑菇树林",
  queued:"排队中", running:"运行中", finished:"已执行", cancelled:"已取消",
  interrupted:"已中断", error:"出错", completed:"目标完成", stopped:"已停止",
  failed:"目标失败", verified:"校验完成", run:"视觉闭环", replay:"动作重放",
  reinfer:"感知重推理", export_bundle:"导出分层包", verify_bundle:"验证分层包"
};
const label = (key) => {
  const saved = catalog?.workspace_maps?.entries.find(entry => entry.selection_id === key);
  return names[key] || (saved ? saved.pack_id + " · v" + saved.version + " · " +
    saved.content_sha256.slice(0, 12) : key);
};
let catalog = null, jobs = [], selected = "", detail = null, evidence = "summary";
let initialMapSelection = new URLSearchParams(location.search).get("map");
let traceOffset = 0, activeView = "runs", sim = null, simEvidence = "observation";
let playTimer = null, selectionRevision = 0, refreshing = false, simBusy = false;
let recordingSessions = [], recordingCoverages = [], selectedRecording = "", recordingDetail = null;
let recordingPlayTimer = null, recordingRevision = 0, recordingsLoaded = false;
let recordingFrameRevision = 0, recordingDisplayedFrame = null;
let recordingTargetRevision = 0, recordingTargetDraft = null, recordingTargetPointer = null;
let recordingTargetSelecting = false, recordingTargetRequest = null;
let trialEvidenceLoaded = false;
let savedResultsLoaded = false, savedResultsLoadRevision = 0, savedResultRevision = 0;
let savedResultFrameRevision = 0, savedResultDetail = null, savedResultFrame = null;
let savedResultImage = null, savedResultPlayTimer = null, savedResultPlaying = false;
let savedResultPlayRevision = 0;
let acceptanceCatalog = null, acceptanceDetail = null, acceptanceLedgerId = "", acceptanceCaseId = "";
let acceptanceRequestRevision = 0, acceptanceBusy = false, acceptanceNeedsRefresh = false;
let acceptanceOffset = 0, acceptanceLoaded = false;
let acceptanceCaseSessions = [], acceptanceCaseSession = null, acceptanceCaseSelections = new Map();
let acceptanceCaseRequestRevision = 0, acceptanceCaseBusy = false;
let acceptanceEnvironmentResult = null;
let feedbackLedgerId = "", feedbackLedgerRevision = null, feedbackInventory = null;
let feedbackMode = "ledger", feedbackPracticeId = "", feedbackPracticeSession = null;
let feedbackOwnedId = "";
let feedbackCaseLedgerId = "", feedbackCaseSessionId = "", feedbackCaseDetail = null;
let feedbackPracticeCatalog = null, feedbackPracticeCatalogRevision = 0, feedbackPracticeCatalogBusy = false;
let feedbackRequestRevision = 0, feedbackSourceRevision = 0, feedbackPreviewRevision = 0;
let feedbackBusy = false, feedbackNeedsRefresh = false, feedbackLoaded = false, feedbackSourceLoading = false;
let feedbackSelectedSource = "", feedbackSourceDetail = null, feedbackImage = null, feedbackMaskPointer = null;
let feedbackDrafts = new Map(), feedbackPreview = null, feedbackViewedFiles = new Set(), feedbackActiveFile = "";
let feedbackPreviewObjectUrl = "", feedbackPreviewFileLoading = false;

async function api(path, body) {
  const options = body === undefined ? {} : {
    method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)
  };
  const response = await fetch("/api/" + path, options);
  if (!response.ok) {
    let msg = response.statusText;
    try { const data = await response.json(); msg = typeof data.detail === "string" ? data.detail : pretty(data.detail); }
    catch { /* A transport rejection can have an empty body. */ }
    const error = new Error(msg || String(response.status));
    error.status = response.status;
    throw error;
  }
  return response.json();
}
function fail(error) { text("global-error", error.message || String(error)); show("global-error", true); }
function bind(id, type, handler) {
  el(id).addEventListener(type, (event) => {
    event.preventDefault();
    show("global-error", false);
    Promise.resolve().then(() => handler(event)).catch(fail);
  });
}
function options(id, items) {
  const select = el(id), previous = select.value;
  select.replaceChildren(...items.map(([key, name]) => new Option(name, key)));
  if (items.some(([key]) => key === previous)) select.value = previous;
}
function displayContent() {
  window.MapleTaskStartPreview?.invalidate("内容目录已更新，请重新预览任务。");
  const groups = [
    ["职业", Object.entries(catalog.classes).map(([key, value]) =>
      [key, [value.version, ...value.skills].join(" · ")])],
    ["地图", Object.entries(catalog.maps).map(([key, value]) => [key, value.join(" → ")])],
    ["感知方式", catalog.models.map(key => [key, key])]
  ];
  const cards = el("content-cards"); cards.replaceChildren();
  for (const [title, entries] of groups) {
    const card = document.createElement("section"); card.className = "panel content-group";
    const header = document.createElement("h2"); header.textContent = title; card.append(header);
    for (const [key, info] of entries) {
      const item = document.createElement("div"); item.className = "content-item";
      const strong = document.createElement("strong"); strong.textContent = label(key);
      const small = document.createElement("small"); small.textContent = info;
      item.append(strong, small); card.append(item);
    }
    cards.append(card);
  }
  for (const id of ["class-select", "sim-class"]) options(id, Object.keys(catalog.classes).map(k=>[k,label(k)]));
  for (const id of ["map-select", "sim-map"]) options(id, Object.keys(catalog.maps).map(k=>[k,label(k)]));
  if (initialMapSelection !== null) {
    const select = el("map-select");
    if (Object.hasOwn(catalog.maps, initialMapSelection)) select.value = initialMapSelection;
    else {
      select.value = "";
      select.setCustomValidity("保存的地图版本不可用，请重新选择地图。");
      fail(new Error("保存的地图版本不可用，请检查地图目录或重新选择地图。"));
    }
    initialMapSelection = null;
  }
  options("model-select", catalog.models.map(k=>[k,label(k)]));
  displayMissions();
  const graphs = Object.keys(catalog.world_graphs);
  show("routes-empty", !graphs.length);
  show("routes-workspace", graphs.length > 0);
  options("route-graph", graphs.map(k => [k, label(k)]));
  if (graphs.length) displayRouteNodes();
  text("bootstrap-json", pretty(catalog));
}
function displayMissions() {
  const ids = catalog.mission_options[el("map-select").value] || [];
  options("mission-select", ids.map(id => [id, label(id)]));
}
bind("map-select", "change", () => {
  el("map-select").setCustomValidity("");
  displayMissions();
});
let routeRevision = 0;
function clearRoute() {
  routeRevision++;
  text("route-status", "选择起终点后查询路线。");
  el("route-steps").replaceChildren();
}
function displayRouteNodes() {
  const graphId = el("route-graph").value;
  const graph = catalog.world_graphs[graphId];
  const nodes = graph.nodes.map(k => [k, label(k)]);
  options("route-source", nodes);
  options("route-target", nodes);
  el("route-source").value = graph.nodes.includes("henesys") ? "henesys" : graph.nodes[0];
  el("route-target").value = graph.nodes.includes("mushroom_forest") ? "mushroom_forest" : graph.nodes.at(-1);
  text("route-scope", graph.scope === "game_reference" ? "按游戏资料登记的连接规划；实录通行情况待验证。" : "按独立模拟样例的有向连接规划。");
  clearRoute();
}
async function queryRoute() {
  clearRoute();
  const revision = routeRevision;
  const graph = el("route-graph").value;
  const query = new URLSearchParams({source:el("route-source").value, target:el("route-target").value});
  text("route-status", "正在查询…");
  let response;
  try { response = await api("world-graphs/" + encodeURIComponent(graph) + "/route?" + query); }
  catch (error) { if (revision === routeRevision) text("route-status", error.message); return; }
  if (revision !== routeRevision) return;
  const route = response.route;
  if (!route) { text("route-status", "已登记的出口无法到达目的地。"); return; }
  if (!route.portals.length) { text("route-status", "起点和终点相同，无需换图。"); return; }
  text("route-status", route.portals.length + " 次换图 · 总代价 " + route.total_cost);
  for (const edge of route.portals) {
    const step = document.createElement("li");
    step.textContent = label(edge.source) + " → " + label(edge.target) + "（出口 ID " + edge.portal_id + "）";
    el("route-steps").append(step);
  }
}
bind("route-graph", "change", displayRouteNodes);
bind("route-source", "change", clearRoute);
bind("route-target", "change", clearRoute);
bind("route-form", "submit", queryRoute);
function chooseView(view) {
  const practiceRoute = feedbackPracticeRoute(view), caseRoute = feedbackCaseRoute(view), ownedRoute = feedbackOwnedRoute(view);
  if (practiceRoute || caseRoute || ownedRoute) view = "feedback";
  if (!["runs","hud","desktop-observation","owned-desktop-practice","recordings","trial","acceptance","feedback","simulator","player-tools","routes","keys","content"].includes(view)) view = "runs";
  if (activeView === "acceptance" && view !== "acceptance") leaveAcceptanceView();
  if (activeView === "runs" && view !== "runs") el("player-environment").open = false;
  if (activeView === "runs" && view !== "runs") window.MapleTaskStartPreview?.leave();
  if (activeView === "runs" && view !== "runs") window.MapleOfflineRunStop?.leave();
  if (activeView === "runs" && view !== "runs") window.MapleSavedRunEvents?.leave();
  const nextPracticeId = practiceRoute || "", nextFeedbackMode = ownedRoute ? "owned_desktop" : caseRoute ? "case" : practiceRoute ? "practice" : "ledger";
  const nextScope = ownedRoute ? "owned_desktop:" + ownedRoute : caseRoute ? "case:" + caseRoute.ledger_id + ":" + caseRoute.case_session_id : nextFeedbackMode + ":" + (practiceRoute || acceptanceLedgerId);
  if (activeView === "feedback" && (view !== "feedback" || feedbackScopeKey() !== nextScope)) leaveFeedbackView();
  if (view === "feedback") {
    feedbackMode = nextFeedbackMode;
    feedbackOwnedId = ownedRoute || "";
    if (caseRoute) { feedbackCaseLedgerId = caseRoute.ledger_id; feedbackCaseSessionId = caseRoute.case_session_id; }
    else { feedbackPracticeId = nextPracticeId; feedbackCaseLedgerId = ""; feedbackCaseSessionId = ""; feedbackCaseDetail = null; }
  }
  activeView = view; stopPlay(); stopRecordingPlay(); stopSavedResultPlay();
  if (view === "runs") window.MapleTaskStartPreview?.enter();
  if (view === "runs") window.MapleOfflineRunStop?.enter();
  if (view === "runs") window.MapleSavedRunEvents?.enter();
  if (view!=="recordings") clearRecordingTarget("加载画面后可选定目标。");
  document.querySelectorAll(".view").forEach(e=>e.classList.toggle("hidden", e.id !== "view-"+view));
  document.querySelectorAll("[data-view]").forEach(e=>e.classList.toggle("active", e.dataset.view===view));
  text("view-label", {runs:"任务与回放", hud:"只读跟随观察", "desktop-observation":"窗口观察", "owned-desktop-practice":"自有窗口练习", recordings:"真实录像复核", trial:"试用验收账本", acceptance:"本次验收", feedback:"本地反馈", simulator:"单步模拟器", "player-tools":"玩家工具", routes:"地图路线", keys:"角色键位", content:"内容与模型"}[view]);
  if (view === "recordings" && !recordingsLoaded) loadRecordings().catch(fail);
  if (view === "recordings" && !savedResultsLoaded) loadSavedResults().catch(fail);
  if (view === "trial" && !trialEvidenceLoaded) loadTrialEvidence().catch(fail);
  if (view === "acceptance" && !acceptanceLoaded) loadAcceptance().catch(fail);
  if (view === "feedback" && !feedbackLoaded) loadFeedback().catch(fail);
}

const savedIssueNames = {
  no_detections:"本帧没有保存的检测框", observation_unknown:"视觉观测未知或过期",
  target_unavailable:"选定目标等待或已失效", movement_unknown:"运动状态未知",
  unmatched_reference:"已提供的人工参考未匹配", wrong_other_actor:"选中了其他人物",
  localization_mismatch:"目标定位不匹配", missed_visible_target:"漏掉可见目标",
  selected_when_not_visible:"参考不可见时仍选中", ambiguous_reference_match:"参考匹配有歧义",
  movement_reference_mismatch:"运动候选与人工参考不一致"
};
const savedStateNames = {
  known:"可用观测", unknown:"未知", stale:"过期", conflicted:"冲突",
  waiting:"等待选定目标", selected:"已选定（保存结果）", invalidated:"目标已失效",
  evaluation:"有本轮人工参考", excluded:"本轮排除的参考", reviewed:"已人工复核",
  near_rope:"靠近绳索候选", climbing_candidate:"攀爬候选", platform_arrival_candidate:"到达平台候选",
  correct_target:"匹配参考目标", correct_abstention_not_visible:"参考不可见，保持未选定",
  unreviewed:"未人工审核", reference_uncertain:"人工参考不确定", ...savedIssueNames
};
const savedBenchmarkNames = {
  recording_candidate_benchmark:"人物与名字候选评分",
  recording_assigned_candidate_benchmark:"按冻结分配的候选评分",
  recording_actor_benchmark:"选定人物身份评分", recording_movement_benchmark:"运动候选评分"
};
function savedMetrics(id, values) {
  el(id).replaceChildren(...values.map(([name, value]) => {
    const item = document.createElement("div"); item.className = "metric";
    const title = document.createElement("dt"), result = document.createElement("dd");
    title.textContent = name; result.textContent = value === null || value === undefined ? "无可评分分母" : String(value);
    item.append(title, result); return item;
  }));
}
function savedPercent(value) { return typeof value === "number" ? (100 * value).toFixed(2) + "%" : null; }
function stopSavedResultPlay() {
  savedResultPlayRevision++;
  savedResultPlaying = false;
  if (savedResultPlayTimer !== null) clearTimeout(savedResultPlayTimer);
  savedResultPlayTimer = null;
  el("saved-result-play").textContent = "▷";
  el("saved-result-play").setAttribute("aria-label", "播放已有分析帧");
}
function clearSavedResult() {
  stopSavedResultPlay(); savedResultRevision++; savedResultFrameRevision++;
  savedResultDetail = null; savedResultFrame = null; savedResultImage = null;
  text("saved-result-initialization", ""); show("saved-result-initialization", false);
  show("saved-result-detail", false); show("saved-result-canvas", false);
  el("saved-result-canvas").getContext("2d").clearRect(0, 0, el("saved-result-canvas").width, el("saved-result-canvas").height);
  delete el("saved-result-canvas").dataset.sourceSequence; delete el("saved-result-canvas").dataset.frameRgbSha256;
  el("saved-result-preview-details").open = false;
  el("saved-result-preview").removeAttribute("src"); show("saved-result-preview", false);
  el("saved-result-viewport").classList.remove("zoomed");
  el("saved-result-zoom").setAttribute("aria-pressed", "false");
  el("saved-result-zoom").textContent = "放大 2×";
}
async function loadSavedResults(reload = false) {
  const request = ++savedResultsLoadRevision;
  clearSavedResult(); show("saved-results-workspace", false);
  text("saved-results-status", "正在读取结果目录并检查源像素与文件绑定…");
  el("saved-results-reload").disabled = true;
  try {
    const data = await api("recording-results" + (reload ? "/reload" : ""), reload ? {} : undefined);
    if (request !== savedResultsLoadRevision) return;
    savedResultsLoaded = true; text("saved-results-location", data.location);
    el("saved-results-status").classList.toggle("error", Boolean(data.error));
    text("saved-results-status", data.error ? "结果未载入：" + data.error : data.ready ?
      "已载入 " + data.results.length + " 份只读结果。可查看原始画面、保存的叠加轨迹和评分。" :
      "尚无结果包。将完整 recording-results 文件夹复制到上方位置，再重新读取。");
    options("saved-results-select", data.results.map(item => [item.id, item.title + " · " + item.frames + " 帧"]));
    show("saved-results-workspace", data.ready);
    if (data.ready) await chooseSavedResult();
  } catch (error) {
    if (request === savedResultsLoadRevision) text("saved-results-status", "读取失败：" + error.message);
  } finally {
    if (request === savedResultsLoadRevision) el("saved-results-reload").disabled = false;
  }
}
async function chooseSavedResult() {
  const identity = el("saved-results-select").value;
  clearSavedResult(); const revision = savedResultRevision;
  if (!identity) return;
  const result = await api("recording-results/" + identity);
  if (revision !== savedResultRevision) return;
  savedResultDetail = result;
  el("saved-result-overlay").value = result.tracking_report.frames_with_tracks ? "tracks" : "detections";
  const source = result.source;
  text("saved-results-source", source.source_name + " · 源帧 " + source.source_start_frame + "–" + source.source_end_frame + " · " + source.width + " × " + source.height);
  const actorSpecification = result.tracking_report.actor_selection_analysis?.specification;
  const initialization = actorSpecification?.initialization;
  const freshSegment = initialization?.mode === "fresh_current_observation" &&
    initialization.algorithm_version === "manual-anchor-fresh-state-v1";
  text("saved-result-initialization", freshSegment ? "观察起点为源帧 " + actorSpecification.anchor.source_sequence +
    "：从本帧开始新观察段；不承接此前人物轨迹。" : "");
  show("saved-result-initialization", freshSegment);
  const range = el("saved-result-range"); range.max = result.frames.length - 1; range.value = 0;
  el("saved-result-source-frame").min = source.source_start_frame;
  el("saved-result-source-frame").max = source.source_end_frame;
  options("saved-result-benchmark", result.benchmarks.length ? result.benchmarks.map((item, index) => [String(index), savedBenchmarkNames[item.kind] || item.kind]) : [["", "未附评分报告"]]);
  el("saved-result-benchmark").disabled = !result.benchmarks.length;
  text("saved-result-source-json", pretty({source, detector:result.tracking_report.detector_metadata,
    tracking_window_id:result.tracking_report.tracking_window_id, display_checks:result.checks,
    limitations:result.tracking_report.limitations}));
  show("saved-result-detail", true); displaySavedBenchmark();
  await loadSavedResultFrame(0);
}
function currentSavedBenchmark() {
  const value = el("saved-result-benchmark").value;
  return value === "" || !savedResultDetail ? null : savedResultDetail.benchmarks[Number(value)];
}
function displaySavedBenchmark() {
  const benchmark = currentSavedBenchmark();
  const values = [];
  if (benchmark) {
    const report = benchmark.report;
    if (report.class_metrics_on_complete_frames) {
      values.push(["复核帧 / 全部回放帧", [report.reviewed_frames,report.frames_processed].map(v => v ?? "—").join(" / ")]);
      for (const [name, metrics] of Object.entries(report.class_metrics_on_complete_frames)) {
        values.push([name + " 完整复核 TP / FP / FN", [metrics.micro?.tp, metrics.micro?.fp, metrics.micro?.fn].map(v => v ?? "—").join(" / ")]);
        values.push([name + " 完整复核精确率", savedPercent(metrics.micro?.precision)]);
        values.push([name + " 完整复核召回", savedPercent(metrics.micro?.recall)]);
        const known = report.known_reference_coverage?.[name];
        if (known) values.push([name + " 已提供参考命中", known.matched_objects + " / " + known.reference_objects]);
      }
      if (report.pair_metrics_on_complete_frames) values.push(["完整复核配对 正确 / 提出 / 参考", [report.pair_metrics_on_complete_frames.correct, report.pair_metrics_on_complete_frames.proposed_pairs, report.pair_metrics_on_complete_frames.reference_pairs].join(" / ")]);
    } else if (report.metrics) {
      for (const [key, name] of [["target_recall","目标召回"],["visible_selection_coverage","目标可见时选择覆盖"],["selection_coverage","可判定参考的选择覆盖"],["not_visible_selection_rate","目标不可见时仍选择比例"]]) values.push([name,savedPercent(report.metrics[key])]);
      values.push(["正确目标 / 可见参考", [report.metrics.correct_target_frames, report.metrics.visible_target_frames].map(v => v ?? "—").join(" / ")]);
      values.push(["错人 / 定位不符 / 歧义", [report.outcomes?.wrong_other_actor, report.outcomes?.localization_mismatch, report.outcomes?.ambiguous_reference_match].map(v => v ?? "—").join(" / ")]);
      values.push(["参考可见 / 不可见 / 不确定 / 未审", [report.coverage?.visible, report.coverage?.not_visible, report.coverage?.uncertain, report.coverage?.unreviewed].map(v => v ?? "—").join(" / ")]);
    } else if (report.predicates) {
      for (const [key, metrics] of Object.entries(report.predicates)) values.push([key + " recall", savedPercent(metrics.recall)]);
    }
    const projection = benchmark.kind === "recording_assigned_candidate_benchmark" ?
      (benchmark.checks.projection_assignment_revalidated ? " 冻结集合、分配与投影已重新核对。" : " 未提供完整集合，本次未重验完整分配与投影。") : "";
    text("saved-result-benchmark-scope", "显示保存的评分；未审或不确定参考不算成功。" + projection);
    text("saved-result-benchmark-json", pretty({saved_report:report, report_sha256:benchmark.report_sha256, current_display_checks:benchmark.checks}));
  } else {
    text("saved-result-benchmark-scope", "这份结果只有轨迹；没有人工评分，不能据检测框数量推导准确率。");
    text("saved-result-benchmark-json", "未附评分报告。");
  }
  savedMetrics("saved-result-score-metrics", values);
  displaySavedFrameStatus(); drawSavedResult();
}
function savedResultUrl(suffix) { return "/api/recording-results/" + savedResultDetail.id + suffix; }
async function loadSavedResultFrame(index) {
  if (!savedResultDetail) return;
  index = Math.min(savedResultDetail.frames.length - 1, Math.max(0, Number(index)));
  if (!Number.isInteger(index)) return;
  const revision = savedResultRevision, frameRevision = ++savedResultFrameRevision;
  const identity = savedResultDetail.id;
  savedResultFrame = null; savedResultImage = null;
  delete el("saved-result-canvas").dataset.sourceSequence; delete el("saved-result-canvas").dataset.frameRgbSha256;
  show("saved-result-canvas", false); show("saved-result-frame-empty", true);
  text("saved-result-frame-empty", "读取画面与保存的轨迹中…");
  text("saved-result-frame-caption", "正在读取源帧 " + savedResultDetail.frames[index].source_sequence);
  el("saved-result-range").value = index;
  el("saved-result-source-frame").value = savedResultDetail.frames[index].source_sequence;
  el("saved-result-zoom").disabled = true;
  displaySavedFrameStatus();
  try {
    const framePath = "recording-results/" + identity + "/frames/" + index;
    const picture = new Image();
    const loaded = new Promise((resolve, reject) => {
      picture.onload = () => resolve(picture);
      picture.onerror = () => reject(new Error("原始帧读取失败；源像素可能已改变，请重新读取结果。"));
      picture.src = "/api/" + framePath + "/image";
    });
    const [frame] = await Promise.all([api(framePath), loaded]);
    if (revision !== savedResultRevision || frameRevision !== savedResultFrameRevision) return;
    savedResultFrame = frame; savedResultImage = picture;
    show("saved-result-frame-empty", false); show("saved-result-canvas", true);
    el("saved-result-zoom").disabled = false;
    const row = frame.tracking;
    text("saved-result-frame-caption", "源帧 " + row.source_sequence + " · 窗口第 " + row.sequence + " 帧 · 原片 " + row.source_timestamp_ms + " ms · 窗口 " + row.timestamp_ms + " ms");
    displaySavedFrameStatus(); drawSavedResult();
  } catch (error) {
    if (revision !== savedResultRevision || frameRevision !== savedResultFrameRevision) return;
    stopSavedResultPlay(); text("saved-result-frame-empty", error.message);
    text("saved-result-frame-caption", "未显示这帧；请检查结果包并重新读取。");
  }
}
function displaySavedFrameStatus() {
  if (!savedResultFrame) {
    savedMetrics("saved-result-frame-metrics", []); text("saved-result-frame-status", "读取当前帧中…");
    text("saved-result-frame-json", ""); text("saved-result-issue-status", ""); return;
  }
  const row = savedResultFrame.tracking, observation = row.belief.observation;
  const state = row.actor_selection?.status;
  savedMetrics("saved-result-frame-metrics", [["检测框", observation.detections.length], ["轨迹假设", row.belief.tracks.length],
    ["观测", savedStateNames[observation.status] || observation.status], ["选定目标", state ? savedStateNames[state] || state : "未启用目标选择"]]);
  const info = [];
  if (!row.actor_selection && observation.detections.length && !row.belief.tracks.length) info.push("保存了 " + observation.detections.length + " 个候选框，未形成轨迹；未启用目标选择。");
  if (row.actor_selection) info.push((savedStateNames[state] || state) + " · " + row.actor_selection.reason);
  if (row.movement) info.push((savedStateNames[row.movement.state] || row.movement.state) + " · " + (row.movement.reasons || []).join("、"));
  const benchmarkIndex = Number(el("saved-result-benchmark").value);
  const benchmark = savedResultFrame.benchmarks[benchmarkIndex];
  if (benchmark) {
    const diagnostic = benchmark.diagnostic;
    info.push(savedStateNames[diagnostic.outcome] || savedStateNames[diagnostic.review_status] || diagnostic.review_status || "有保存的逐帧诊断");
    if (benchmark.display_comparison) info.push("已提供参考未匹配 " + benchmark.display_comparison.unmatched_reference_ids.length + " 个（按原报告阈值做显示对照）");
  }
  if (!info.length) info.push("按保存轨迹显示；检测缺失不能证明目标不存在。");
  text("saved-result-frame-status", info.join("；"));
  const issues = savedResultFrame.issues.map(key => savedIssueNames[key] || key);
  text("saved-result-issue-status", issues.length ? issues.join("；") : "本帧没有已登记的问题标记；这不等于已人工确认正确。");
  text("saved-result-frame-json", pretty({tracking:row, benchmark:benchmark || null, issues:savedResultFrame.issues}));
}
function drawSavedResult() {
  if (!savedResultImage || !savedResultFrame) return;
  const canvas = el("saved-result-canvas"), picture = savedResultImage;
  const scale = Math.min(1, 1600 / picture.naturalWidth);
  canvas.width = Math.round(picture.naturalWidth * scale); canvas.height = Math.round(picture.naturalHeight * scale);
  const context = canvas.getContext("2d"); context.drawImage(picture, 0, 0, canvas.width, canvas.height);
  const fontSize = Math.max(9, Math.min(15, canvas.width / 80));
  const box = (coordinates, color, caption, dashed = false) => {
    if (!Array.isArray(coordinates)) return;
    const [x1,y1,x2,y2] = coordinates.map(value => value * scale);
    context.strokeStyle = color; context.lineWidth = Math.max(1.5, canvas.width / 700);
    context.setLineDash(dashed ? [5,3] : []); context.strokeRect(x1,y1,x2-x1,y2-y1); context.setLineDash([]);
    context.font = fontSize + "px sans-serif";
    const captionWidth = Math.min(canvas.width, context.measureText(caption).width + 5);
    const labelX = Math.max(0, Math.min(x1, canvas.width-captionWidth)), labelY = Math.max(fontSize+3, y1);
    context.fillStyle = "#102222dc"; context.fillRect(labelX,labelY-fontSize-3,captionWidth,fontSize+3);
    context.fillStyle = color; context.fillText(caption,labelX+2,labelY-2,canvas.width-labelX);
  };
  const row = savedResultFrame.tracking, overlay = el("saved-result-overlay").value;
  if (overlay === "detections") {
    for (const detection of row.belief.observation.detections) box(detection.bbox,"#51e598",detection.class_id + " " + detection.confidence.toFixed(2));
  } else if (overlay === "tracks") {
    for (const track of row.belief.tracks) {
      const selected = row.actor_selection?.status === "selected" && row.actor_selection.actor_track_id === track.track_id;
      const color = selected ? "#64baff" : !track.observed_this_frame ? "#b8c2c8" : track.identity_uncertain ? "#ffbd59" : "#51e598";
      box(track.bbox,color,(selected ? "TARGET " : "") + track.track_id + " " + track.class_id,!track.observed_this_frame);
    }
  }
  if (el("saved-result-references").checked) {
    const benchmark = savedResultFrame.benchmarks[Number(el("saved-result-benchmark").value)], reference = benchmark?.reference;
    if (reference) {
      if (reference.actor_bbox) box(reference.actor_bbox,"#e5a0ff","REF target",true);
      for (const actor of reference.other_actors || []) box(actor.bbox,"#e5a0ff","REF " + actor.actor_id,true);
      if (reference.split === "evaluation") for (const object of reference.objects || []) {
        const missed = benchmark.display_comparison?.unmatched_reference_ids.includes(object.object_id);
        box(object.bbox,missed ? "#ff7e82" : "#e5a0ff",(missed ? "MISS " : "REF ") + object.object_id,true);
      }
    }
  }
  canvas.dataset.sourceSequence = row.source_sequence; canvas.dataset.frameRgbSha256 = row.frame_rgb_sha256;
}
function savedFrameHasIssue(frame) {
  const filter = el("saved-result-filter").value;
  return frame.issues.some(issue => filter === "any" || (filter === "unknown" ?
    ["observation_unknown","target_unavailable","movement_unknown"].includes(issue) :
    ["unmatched_reference","wrong_other_actor","localization_mismatch","missed_visible_target","selected_when_not_visible","ambiguous_reference_match","movement_reference_mismatch"].includes(issue)));
}
async function moveSavedIssue(direction) {
  stopSavedResultPlay(); if (!savedResultDetail) return;
  const index = Number(el("saved-result-range").value), frames = savedResultDetail.frames;
  for (let next = index + direction; next >= 0 && next < frames.length; next += direction) {
    if (savedFrameHasIssue(frames[next])) { await loadSavedResultFrame(next); return; }
  }
  text("saved-result-issue-status", direction > 0 ? "后续没有此类问题标记。" : "之前没有此类问题标记。");
}
async function advanceSavedResult(playRevision) {
  if (playRevision !== savedResultPlayRevision || !savedResultPlaying || !savedResultDetail) return;
  const revision = savedResultRevision, index = Number(el("saved-result-range").value);
  if (index >= savedResultDetail.frames.length - 1) { stopSavedResultPlay(); return; }
  await loadSavedResultFrame(index + 1);
  if (playRevision !== savedResultPlayRevision || !savedResultPlaying || revision !== savedResultRevision || !savedResultFrame) return;
  scheduleSavedResult();
}
function scheduleSavedResult() {
  const playRevision = savedResultPlayRevision;
  const index = Number(el("saved-result-range").value), frames = savedResultDetail.frames;
  const delay = frames[index + 1] ? Math.min(2000, Math.max(40, frames[index + 1].timestamp_ms - frames[index].timestamp_ms)) : 100;
  savedResultPlayTimer = setTimeout(() => {
    if (playRevision !== savedResultPlayRevision) return;
    savedResultPlayTimer = null;
    advanceSavedResult(playRevision).catch(fail);
  }, delay);
}
bind("saved-results-reload", "click", () => loadSavedResults(true));
bind("saved-results-select", "change", chooseSavedResult);
bind("saved-result-benchmark", "change", displaySavedBenchmark);
bind("saved-result-overlay", "change", drawSavedResult);
bind("saved-result-references", "change", drawSavedResult);
bind("saved-result-range", "input", () => { stopSavedResultPlay(); return loadSavedResultFrame(el("saved-result-range").value); });
bind("saved-result-prev", "click", () => { stopSavedResultPlay(); return loadSavedResultFrame(Number(el("saved-result-range").value)-1); });
bind("saved-result-next", "click", () => { stopSavedResultPlay(); return loadSavedResultFrame(Number(el("saved-result-range").value)+1); });
bind("saved-result-issue-prev", "click", () => moveSavedIssue(-1));
bind("saved-result-issue-next", "click", () => moveSavedIssue(1));
bind("saved-result-filter", "change", displaySavedFrameStatus);
bind("saved-result-seek", "submit", () => {
  stopSavedResultPlay(); if (!savedResultDetail) return;
  const index = savedResultDetail.frames.findIndex(frame => frame.source_sequence === Number(el("saved-result-source-frame").value));
  if (index < 0) { text("saved-result-issue-status", "此源帧不在当前结果中。"); return; }
  return loadSavedResultFrame(index);
});
bind("saved-result-zoom", "click", () => {
  if (!savedResultImage) return;
  const zoomed = el("saved-result-viewport").classList.toggle("zoomed");
  el("saved-result-zoom").setAttribute("aria-pressed", String(zoomed));
  el("saved-result-zoom").textContent = zoomed ? "还原大小" : "放大 2×";
});
bind("saved-result-play", "click", () => {
  if (savedResultPlaying) { stopSavedResultPlay(); return; }
  if (!savedResultFrame || Number(el("saved-result-range").value) >= savedResultDetail.frames.length-1) return;
  savedResultPlaying = true; el("saved-result-play").textContent = "Ⅱ";
  el("saved-result-play").setAttribute("aria-label", "暂停已有分析帧"); scheduleSavedResult();
});
el("saved-result-preview-details").addEventListener("toggle", () => {
  if (!el("saved-result-preview-details").open || !savedResultDetail) {
    el("saved-result-preview").removeAttribute("src"); show("saved-result-preview", false); return;
  }
  const revision = savedResultRevision, image = new Image();
  text("saved-result-preview-status", "读取保存的采样预览中…");
  image.onload = () => {
    if (revision !== savedResultRevision || !el("saved-result-preview-details").open) return;
    const previous = el("saved-result-preview");
    image.id = previous.id; image.alt = previous.alt; image.className = previous.className;
    previous.replaceWith(image); show("saved-result-preview", true);
    text("saved-result-preview-status", "保存的 " + savedResultDetail.tracking_report.preview_frames + " 个采样帧；本次未重新生成。");
  };
  image.onerror = () => {
    if (revision === savedResultRevision) text("saved-result-preview-status", "采样预览读取失败；请重新读取结果。");
  };
  image.src = savedResultUrl("/preview");
});

async function loadTrialEvidence() {
  const data = await api("trial-evidence");
  trialEvidenceLoaded = true;
  show("trial-empty", !data.configured);
  show("trial-workspace", data.configured);
  if (!data.configured) return;
  const laneNames = {real_recording:"真实录像", synthetic_mechanics:"合成机制", role_binding:"角色键位", ammunition:"耗镖"};
  const cards = el("trial-lanes"); cards.replaceChildren();
  for (const [lane, facts] of Object.entries(data.evidence_lanes)) {
    const card = document.createElement("section"); card.className = "panel content-group";
    const heading = document.createElement("h2"); heading.textContent = laneNames[lane] || lane; card.append(heading);
    for (const [key, value] of Object.entries(facts)) {
      const item = document.createElement("div"); item.className = "content-item";
      const strong = document.createElement("strong"); strong.textContent = key;
      const small = document.createElement("small"); small.textContent = typeof value === "object" ? pretty(value) : String(value);
      item.append(strong, small); card.append(item);
    }
    cards.append(card);
  }
  text("trial-status", data.verified ? "四栏已复验" : "未通过");
  text("trial-json", pretty(data));
}

const acceptanceStatusNames = {not_run:"未执行", passed:"历史登记符合", failed:"历史登记不符合", blocked:"受阻", unknown:"无法判断", evidence_unverified:"证据待核对", reported_match:"用户观察：符合", reported_mismatch:"用户观察：不符合", reported_unknown:"用户观察：无法判断"};
const acceptanceAssociationNames = {linked:"已关联本步软件记录",partial:"自动证据不完整",observation_only:"仅用户观察，尚无自动证据",unavailable:"自动证据不可用",adapter_not_implemented:"本步自动证据尚未接入"};
const acceptanceBlockerNames = {
  release_qualification_validator_not_implemented:"最终发布资格尚未完成独立核验。",
  developer_records_incomplete:"开发方仍有待完成或待复验项目。",
  binding_incomplete:"版本、环境或支持条件尚未完整绑定。",
  evidence_missing_or_changed:"部分已登记证据已变化或不可读取。"
};
function acceptanceNode(tag, value = "", className = "") {
  const node = document.createElement(tag); node.textContent = value;
  if (className) node.className = className;
  return node;
}
function acceptanceList(id, values) {
  el(id).replaceChildren(...values.map(value => acceptanceNode("li", String(value))));
}
let environmentRequest = 0;
function environmentResourceText(reading, byteCount = false) {
  if (reading?.value == null) {
    return reading?.unavailable_reason === "unsupported_platform" ? "当前系统暂不支持读取" : "未取得";
  }
  if (!byteCount) return String(reading.value);
  const bytes = BigInt(reading.value);
  const hundredths = bytes * 100n / (1024n ** 3n);
  return (hundredths / 100n) + "." + String(hundredths % 100n).padStart(2, "0") +
    " GiB（" + bytes.toLocaleString("zh-CN") + " 字节）";
}
async function loadPlayerEnvironment() {
  const request = ++environmentRequest;
  const current = () => request === environmentRequest && activeView === "runs" && el("player-environment").open;
  show("player-environment-facts", false);
  el("player-environment-runtime").replaceChildren();
  acceptanceList("player-environment-requirements", []);
  if (!current()) return;
  text("player-environment-status", "正在读取工作台所在电脑的环境…");
  try {
    const data = await api("acceptance/current-environment");
    if (!current()) return;
    const {os, python, package:pkg} = data.observed;
    const resources = data.resources;
    const rows = [["操作系统", [os.system, os.release].filter(Boolean).join(" ")],
      ["系统版本 / 构建号", os.version], ["系统报告的架构", os.machine],
      ["系统逻辑处理器数", environmentResourceText(resources?.logical_cpu_count)],
      ["系统物理内存总量", environmentResourceText(resources?.physical_memory_total_bytes, true)],
      ["工作目录所在磁盘可用空间", environmentResourceText(resources?.workspace_free_bytes, true)],
      ["资源信息读取时间（UTC）", resources?.observed_at_utc],
      ["工作台 Python", [python.implementation, python.version].filter(Boolean).join(" ")],
      ["工作台软件包版本", pkg.version],
      ["本地源文件与资源摘要", pkg.fingerprint_sha256],
      ["已核对的安装 wheel", data.installed_wheel?.name],
      ["安装清单声明的源码提交", data.manifest_source_commit]];
    for (const [label, value] of rows) {
      const item = acceptanceNode("div");
      item.append(acceptanceNode("dt", label), acceptanceNode("dd", value || "未取得"));
      el("player-environment-runtime").append(item);
    }
    const labels = {minimum_supported_windows_environment:"最低 Windows 环境", minimum_free_storage:"可用空间",
      installation_permissions:"安装权限", installation_network_requirement:"安装联网条件"};
    acceptanceList("player-environment-requirements", Object.entries(labels).map(([key, label]) => {
      const value = data.declared_requirements[key];
      return label + " · " + (value == null ? "发布计划尚未声明" :
        (typeof value === "string" ? value : JSON.stringify(value)) + "（计划已声明，尚未核验）");
    }));
    const count = data.supported_combination_count;
    text("player-environment-status", (count === null ? "支持清单未登记。" : "当前计划登记了 " + count + " 个支持组合。") +
      "工作台尚未验证这台电脑的真实客户端、窗口或输入方式。");
    show("player-environment-facts", true);
  } catch (error) {
    if (current()) text("player-environment-status", "无法读取当前环境，请重新打开检查。" + error.message);
  }
}
bind("player-environment", "toggle", loadPlayerEnvironment);
function acceptanceBadge(status, value) {
  const tone = {passed:"success", failed:"failed", blocked:"failed", unknown:"unknown", evidence_unverified:"unverified",reported_match:"observation",reported_mismatch:"observation",reported_unknown:"unknown"}[status] || "cancelled";
  return acceptanceNode("span", value || acceptanceStatusNames[status] || status, "badge " + tone);
}
function acceptanceDate(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value || "时间未记录") : date.toLocaleString("zh-CN");
}
function acceptanceError(error, target = "acceptance-record-status") {
  el(target).classList.add("error");
  if (error.status === 409) {
    acceptanceNeedsRefresh = true;
    text(target, "这份记录或证据已发生变化。本次提交未被自动重试，请重新读取，核对最新内容后再明确提交。");
  } else text(target, "操作未完成：" + error.message);
  el("acceptance-confirm").checked = false;
}
function leaveAcceptanceView() {
  acceptanceRequestRevision++; acceptanceBusy = false; acceptanceLoaded = false;
  acceptanceCaseRequestRevision++; acceptanceCaseBusy = false;
  acceptanceEnvironmentResult = null;
  el("acceptance-confirm").checked = false;
  updateAcceptanceControls();
}
function acceptanceCurrent(request, id = acceptanceLedgerId) {
  return request === acceptanceRequestRevision && activeView === "acceptance" && id === acceptanceLedgerId;
}
function renderAcceptanceContext() {
  const ledger = acceptanceDetail?.ledger;
  const binding = (ledger ? ledger.binding : acceptanceCatalog?.context?.binding) || {};
  const release = binding.release_configuration || {}, environment = binding.environment || {};
  const system = environment.os?.system || environment.system || environment.platform?.system;
  const python = environment.python?.version || environment.python_version;
  const packageVersion = environment.package?.version || environment.package_version || environment.application_version;
  const values = [["发布版本", release.release_id || "尚未绑定正式发布"],
    ["运行系统", system || (Object.keys(environment).length ? "已采集，详见环境记录" : "尚未采集")],
    ["Python / 安装版本", [python, packageVersion].filter(Boolean).join(" / ") || "详见版本记录"],
    ["支持组合", binding.support_combination?.title || binding.support_combination?.id || "尚未确认"]];
  el("acceptance-context").replaceChildren(...values.map(([name, value]) => {
    const item = document.createElement("div"); item.append(acceptanceNode("dt", name), acceptanceNode("dd", String(value))); return item;
  }));
  const planDigest = ledger ? ledger.plan_sha256 : acceptanceCatalog?.plan_sha256;
  text("acceptance-plan-origin", ledger ? "所选记录保存的计划原文 SHA-256" : "当前随包计划原文 SHA-256");
  text("acceptance-plan-sha", typeof planDigest === "string" && /^[a-f0-9]{64}$/.test(planDigest) ? planDigest : "未记录");
  const installation = environment.installation;
  const fromLocalBundle = installation?.source_identity_origin === "local_manifest_claim_with_package_bytes_bound"
    && installation.installed_files_match_wheel === true && installation.source_checkout?.commit === release.source_commit;
  text("acceptance-code-origin", fromLocalBundle ? "本地安装清单声明的源码提交" : "环境记录中的源码提交");
  text("acceptance-code-commit", typeof release.source_commit === "string" && /^[a-f0-9]{40}$/.test(release.source_commit) ? release.source_commit : "未记录");
  text("acceptance-context-json", pretty({binding, plan_sha256:planDigest,
    context:ledger ? undefined : acceptanceCatalog?.context, readiness:ledger?.readiness}));
  const plan = ledger ? ledger.plan_snapshot : acceptanceCatalog?.plan;
  const matrix = plan?.support_matrix;
  const supported = matrix?.supported_combinations;
  text("acceptance-support-status", Array.isArray(supported)
    ? "本计划登记了 " + supported.length + " 个支持组合"
    : "本计划缺少支持组合清单");
  const supportRows = Array.isArray(supported) ? supported.map(row => "支持清单登记 · " + (row?.combination_id || "组合编号未记录")) : [];
  for (const row of Array.isArray(matrix?.planned_combinations) ? matrix.planned_combinations : []) {
    const maps = Array.isArray(row?.maps) && row.maps.length ? row.maps.join("、") : "地图待确定";
    supportRows.push("规划 · " + (row?.title || row?.id || "组合名称未记录") + " · " + maps);
  }
  acceptanceList("acceptance-support-rows", supportRows);
  const model = plan?.current_evidence_boundary, matches = model?.v6_strict_post_anchor_actor_matches;
  const validCount = value => Number.isSafeInteger(value) && value >= 0;
  const ratio = validCount(matches?.numerator) && validCount(matches?.denominator) && matches.denominator > 0 && matches.numerator <= matches.denominator
    ? matches.numerator + "/" + matches.denominator : "未记录有效计数";
  const uncertain = validCount(model?.v6_uncertain_reference_frames)
    ? "判定不确定的参考帧有 " + model.v6_uncertain_reference_frames + " 帧。"
    : "不确定参考帧数未记录。";
  text("acceptance-model-measurement", "计划引用的 v6 真实录像评测中，锚点后主角匹配 " + ratio + "。" + uncertain);
  text("acceptance-model-admission", model?.v6_candidate_promoted === false ? "该录像评测候选尚未获准启用。" : "候选启用情况请核对对应版本的准入记录。");
  acceptanceList("acceptance-plan-sources", Array.isArray(plan?.governing_sources) ? plan.governing_sources : []);
  const blockers = ledger?.readiness?.blockers?.map(key => acceptanceBlockerNames[key] || key) || [];
  const planned = (plan?.current_blockers || []).filter(item => item.resolved !== true).map(item => item.description);
  acceptanceList("acceptance-blockers", [...new Set([...blockers, ...planned])]);
  text("acceptance-readiness", "统一验收尚未开放");
  show("acceptance-overview", true);
  text("acceptance-scope", "当前仍在研发，最终发布资格未确认。完整 v8 范围保持不变；查看或保存本地记录不会启动任务，也不会把开发检查写成用户确认。");
}
function renderAcceptanceDeveloperPlan() {
  const ledger = acceptanceDetail?.ledger, plan = ledger ? ledger.plan_snapshot : acceptanceCatalog?.plan;
  const container = el("acceptance-developer-plan"); container.replaceChildren();
  const userPlan = el("acceptance-user-plan"); userPlan.replaceChildren(); show("acceptance-plan-only", Boolean(plan) && !ledger);
  show("acceptance-developer-section", Boolean(plan));
  if (!plan) return;
  if (!ledger) {
    for (const item of plan.user_cases) {
      const section = acceptanceNode("details", "", "acceptance-plan-group");
      section.append(acceptanceNode("summary", item.id + " · " + item.title));
      for (const [heading, value] of [["届时怎么做", item.user_action], ["预期与通过条件", item.expected_and_pass]]) {
        const content = acceptanceNode("div", "", "acceptance-instruction");
        content.append(acceptanceNode("h3", heading), acceptanceNode("p", value)); section.append(content);
      }
      for (const [heading, values] of [["遇到这些现象应停止", item.blocking_observations], ["软件应自动记录什么", item.automatic_records]]) {
        section.append(acceptanceNode("h3", heading));
        const list = acceptanceNode("ul", "", "acceptance-list"); list.append(...(values || []).map(value => acceptanceNode("li", value))); section.append(list);
      }
      userPlan.append(section);
    }
    text("acceptance-user-plan-count", plan.user_cases.length + " 项");
  }
  let count = 0;
  for (const [key, title] of [["deliveries", "交付物"], ["developer_gates", "开发方交付前检查"], ["full_v8_coverage", "完整 v8 能力范围"]]) {
    const rows = plan[key] || []; count += rows.length;
    const section = document.createElement("details"); section.className = "acceptance-plan-group";
    section.append(acceptanceNode("summary", title + " · " + rows.length + " 项"));
    const current = new Map((ledger?.developer?.[key] || []).map(row => [row.id, row]));
    for (const item of rows) {
      const entry = acceptanceNode("article", "", "acceptance-plan-item"), header = document.createElement("header");
      header.append(acceptanceNode("span", item.id, "section-number"), acceptanceNode("strong", item.title),
        acceptanceBadge(current.get(item.id)?.effective_status || "not_run", current.get(item.id)?.effective_status === "passed" ? "已登记通过" : undefined));
      entry.append(header);
      const requirement = item.acceptance_requirement || item.required_evidence;
      if (requirement) entry.append(acceptanceNode("p", requirement));
      if (item.pass_conditions?.length) {
        const list = acceptanceNode("ul", "", "acceptance-list");
        list.append(...item.pass_conditions.map(value => acceptanceNode("li", value))); entry.append(list);
      }
      section.append(entry);
    }
    container.append(section);
  }
  text("acceptance-developer-count", count + " 项");
}
function acceptanceObservationLabel(entry) {
  return entry?.status?.startsWith("reported_") ? acceptanceStatusNames[entry.status] : entry?.choice || acceptanceStatusNames[entry?.effective_status || entry?.status] || "未执行";
}
function acceptanceIsObservation(entry) { return entry?.kind === "user_observation" || entry?.observation_scope === "user_report_only_not_release_acceptance" || Boolean(entry?.status?.startsWith("reported_")); }
function acceptanceDisplayStatus(entry) { return acceptanceIsObservation(entry) ? entry.status : entry?.effective_status || entry?.status || "not_run"; }
function acceptanceCaseKey() { return acceptanceLedgerId + ":" + acceptanceCaseId; }
function acceptanceCaseBase(ledgerId = acceptanceLedgerId, sessionId = acceptanceCaseSession?.case_session_id) {
  return "acceptance/ledgers/" + encodeURIComponent(ledgerId) + "/case-sessions" + (sessionId ? "/" + encodeURIComponent(sessionId) : "");
}
function acceptanceRequestId() { return crypto.randomUUID().replaceAll("-", ""); }
const acceptanceCaseAdapters = {UA02:"environment_snapshot_v1",UA12:"feedback_practice_v1"};
function acceptanceCaseSupported(caseId = acceptanceCaseId) {
  return Boolean(acceptanceCaseAdapters[caseId] && acceptanceDetail?.submission?.supported_case_adapters?.[caseId] === acceptanceCaseAdapters[caseId]);
}
function validateAcceptanceCase(data, ledgerId, sessionId = data?.case_session_id, caseId = "UA12") {
  if (!data || data.ledger_id !== ledgerId || data.case_session_id !== sessionId || !/^[0-9a-f]{32}$/.test(sessionId) || data.case_id !== caseId || !acceptanceCaseAdapters[caseId] || data.adapter !== acceptanceCaseAdapters[caseId] || !Number.isSafeInteger(data.revision) || data.revision < 0 || !Array.isArray(data.events) || !Array.isArray(data.operations)) throw new Error("本步会话的来源或记录不一致，请重新读取。");
  if (caseId === "UA02" && (Object.hasOwn(data, "practice_id") || !Object.hasOwn(data, "snapshot_id") || (data.snapshot_id !== null && !/^[0-9a-f]{32}$/.test(data.snapshot_id)) || data.operations.length > 1 || data.operations.some(operation => operation.action !== "capture_environment" || !/^[0-9a-f]{32}$/.test(operation.request_id) || !/^[0-9a-f]{32}$/.test(operation.operation_id) || !/^[0-9a-f]{64}$/.test(operation.command_sha256) || !["requested","unknown","completed","failed"].includes(operation.state)) || data.events.some(event => event.action !== "capture_environment" || Object.hasOwn(event, "practice_id")) || data.association_status === "linked")) throw new Error("本步环境记录混入了其他来源，请重新读取。");
  if (caseId === "UA02" && (["plan_sha256","binding_sha256","ledger_identity_sha256"].some(key => !/^[0-9a-f]{64}$/.test(data[key])) || data.is_execution_attempt !== false || data.ready_for_user_acceptance !== false)) throw new Error("环境会话的绑定或范围不一致，请重新读取。");
  if (caseId === "UA12" && Object.hasOwn(data, "snapshot_id")) throw new Error("反馈演练不能使用环境记录会话。");
  return data;
}
function acceptanceCaseEventLabel(event) {
  const action = {capture_environment:"记录本次环境",start:"准备演练素材",practice_start:"准备演练素材",preview:"生成实际预览",export:"生成本地反馈包",download:"核验 ZIP 并准备响应"}[event.action] || "软件操作";
  const state = {requested:"已请求",completed:"已完成",failed:"未完成",unknown:"状态待核对"}[event.state] || event.event_type || "已记录";
  return action + " · " + state;
}
function renderAcceptanceCaseSession() {
  const legacy = acceptanceDetail?.submission?.storage_schema_version === 1;
  const supported = !legacy && acceptanceCaseSupported(), environment = supported && acceptanceCaseId === "UA02";
  const selected = acceptanceCaseSession, row = acceptanceDetail?.ledger.user_cases.find(item => item.id === acceptanceCaseId);
  show("acceptance-case-session-controls", supported);
  text("acceptance-case-association-status", legacy ? "旧数据库当前只读。原计划、用户选择和证据保持不变；明确迁移副本前，不创建新版步骤会话。" : !supported ? "本步自动证据尚未接入。可以保存纯用户观察，证据缺失不会被当作已验证通过。" : selected ? (acceptanceAssociationNames[selected.association_status] || "自动证据状态待核对") + "。只关联你明确选择的这一次会话。" : environment ? "未明确关联会话。可只保存用户观察，或建立／选择本步环境会话；不会自动采用最近一次记录。" : "未明确关联会话。可只保存用户观察，或开始／选择本步反馈演练；不会自动采用最近一次演练。");
  text("acceptance-case-start", environment ? "建立本步环境会话" : "开始本步反馈演练");
  show("acceptance-case-open", !environment);
  if (row?.association_status && !selected) text("acceptance-case-association-status", el("acceptance-case-association-status").textContent + " 上次观察：" + (acceptanceAssociationNames[row.association_status] || row.association_status) + "。");
  if (row?.effective_status === "evidence_unverified") text("acceptance-case-association-status", el("acceptance-case-association-status").textContent + " 上次关联的证据当前不可核验；原用户观察保持不变。");
  const select = el("acceptance-case-session-select"); select.replaceChildren(new Option("不关联会话，仅记录观察", ""));
  for (const session of acceptanceCaseSessions) select.append(new Option("本步会话 " + session.case_session_id.slice(0, 8) + " · " + (acceptanceAssociationNames[session.association_status] || "状态待核对"), session.case_session_id));
  select.value = selected?.case_session_id || "";
  show("acceptance-case-session-details", Boolean(selected));
  const events = el("acceptance-case-events"); events.replaceChildren();
  for (const event of selected?.events || []) {
    const item = acceptanceNode("p", acceptanceCaseEventLabel(event), "field-help");
    if (event.error_code) item.append(document.createTextNode(" · " + event.error_code));
    events.append(item);
  }
  if (selected) {
    if (!selected.events.length) events.append(acceptanceNode("p", environment ? "会话已建立，尚未记录环境。" : "会话已建立，尚未进行演练操作。", "field-help"));
    if (!environment) events.append(acceptanceNode("p", "ZIP 读取记录仅表示服务已核验文件并准备响应，不能证明浏览器已经保存到磁盘。", "field-help"));
  }
  renderAcceptanceEnvironment();
  updateAcceptanceControls();
}
async function loadAcceptanceCaseSessions() {
  const ledgerId = acceptanceLedgerId, caseId = acceptanceCaseId, request = ++acceptanceCaseRequestRevision;
  acceptanceCaseSession = null; acceptanceCaseSessions = []; acceptanceCaseBusy = false; acceptanceEnvironmentResult = null;
  if (acceptanceDetail?.submission?.storage_schema_version !== 2 || !acceptanceCaseSupported(caseId)) { renderAcceptanceCaseSession(); return; }
  acceptanceCaseBusy = true; renderAcceptanceCaseSession(); text("acceptance-case-session-status", "正在读取本步会话…");
  const current = () => request === acceptanceCaseRequestRevision && activeView === "acceptance" && ledgerId === acceptanceLedgerId && caseId === acceptanceCaseId;
  try {
    const result = await api(acceptanceCaseBase(ledgerId, null) + "?case_id=" + encodeURIComponent(caseId)); if (!current()) return;
    if (!Array.isArray(result.case_sessions)) throw new Error("本步会话目录不完整。");
    acceptanceCaseSessions = result.case_sessions.map(item => validateAcceptanceCase(item, ledgerId, item.case_session_id, caseId));
    const selectedId = acceptanceCaseSelections.get(ledgerId + ":" + caseId);
    acceptanceCaseSession = acceptanceCaseSessions.find(item => item.case_session_id === selectedId) || null;
    if (selectedId && !acceptanceCaseSession) acceptanceCaseSelections.delete(ledgerId + ":" + caseId);
    text("acceptance-case-session-status", acceptanceCaseSession ? "已恢复你明确选择的本步会话；保存观察前会再次核对记录是否变化。" : "请选择要关联的会话，或保持不关联。创建时间和列表顺序不会决定归属。");
    renderAcceptanceCaseSession();
    await readAcceptanceEnvironment(acceptanceCaseSession, current);
  } catch (error) { if (current()) acceptanceError(error, "acceptance-case-session-status"); }
  finally { if (current()) { acceptanceCaseBusy = false; updateAcceptanceControls(); } }
}
async function selectAcceptanceCaseSession() {
  const sessionId = el("acceptance-case-session-select").value, request = ++acceptanceCaseRequestRevision;
  acceptanceDraftEdited(); acceptanceEnvironmentResult = null;
  const selected = acceptanceCaseSessions.find(item => item.case_session_id === sessionId);
  if (!selected) { acceptanceCaseSelections.delete(acceptanceCaseKey()); acceptanceCaseSession = null; acceptanceCaseBusy = false; renderAcceptanceCaseSession(); return; }
  const ledgerId = acceptanceLedgerId, caseId = acceptanceCaseId;
  acceptanceCaseBusy = true; acceptanceCaseSession = null; renderAcceptanceCaseSession();
  const current = () => request === acceptanceCaseRequestRevision && activeView === "acceptance" && ledgerId === acceptanceLedgerId && caseId === acceptanceCaseId;
  try {
    const data = await api(acceptanceCaseBase(ledgerId, sessionId)); if (!current()) return;
    acceptanceCaseSession = validateAcceptanceCase(data, ledgerId, sessionId, caseId); acceptanceCaseSelections.set(acceptanceCaseKey(), sessionId);
    text("acceptance-case-session-status", "已明确选择此会话。请核对本次观察，再重新确认保存。"); renderAcceptanceCaseSession();
    await readAcceptanceEnvironment(acceptanceCaseSession, current);
  } catch (error) { if (current()) acceptanceError(error, "acceptance-case-session-status"); }
  finally { if (current()) { acceptanceCaseBusy = false; updateAcceptanceControls(); } }
}
function openAcceptanceCaseSession() {
  if (acceptanceBusy || acceptanceCaseBusy || acceptanceNeedsRefresh || !acceptanceCaseSession || acceptanceCaseId !== "UA12") return;
  validateAcceptanceCase(acceptanceCaseSession, acceptanceLedgerId);
  el("acceptance-confirm").checked = false;
  location.hash = "feedback/case/" + acceptanceLedgerId + "/" + acceptanceCaseSession.case_session_id;
}
async function startAcceptanceCaseSession() {
  updateAcceptanceControls(); if (el("acceptance-case-start").disabled) return;
  const id = acceptanceLedgerId, caseId = acceptanceCaseId, request = ++acceptanceRequestRevision;
  const body = {case_id:caseId,expected_revision:acceptanceDetail.ledger.revision,request_id:acceptanceRequestId()};
  acceptanceBusy = true; acceptanceDraftEdited(); text("acceptance-case-session-status", "正在建立仅属于当前记录与 " + caseId + " 的会话…"); updateAcceptanceControls();
  try {
    const data = await api(acceptanceCaseBase(id, null), body); if (!acceptanceCurrent(request, id) || acceptanceCaseId !== caseId) return;
    acceptanceCaseSession = validateAcceptanceCase(data, id, data.case_session_id, caseId); acceptanceCaseSelections.set(acceptanceCaseKey(), data.case_session_id);
    acceptanceEnvironmentResult = null;
    acceptanceCaseSessions.push(data); renderAcceptanceCaseSession();
    if (caseId === "UA12") location.hash = "feedback/case/" + id + "/" + data.case_session_id;
    else text("acceptance-case-session-status", "环境会话已建立，尚未读取新的环境信息。请核对下方范围，再明确记录。");
  } catch (error) { if (acceptanceCurrent(request, id)) acceptanceError(error, "acceptance-case-session-status"); }
  finally { if (acceptanceCurrent(request, id)) { acceptanceBusy = false; updateAcceptanceControls(); } }
}
function environmentObject(value, keys) {
  if (!value || typeof value !== "object" || Array.isArray(value) || Object.keys(value).length !== keys.length || keys.some(key => !Object.hasOwn(value, key))) throw new Error("保存的环境数据字段不完整或混入了其他来源。");
  return value;
}
function validateAcceptanceEnvironment(data, expected, requestId = null) {
  environmentObject(data, ["case_session","result"]);
  const session = validateAcceptanceCase(data.case_session, expected.ledger_id, expected.case_session_id, "UA02");
  if (session.revision < expected.revision || ["plan_sha256","binding_sha256","ledger_identity_sha256"].some(key => session[key] !== expected[key])) throw new Error("环境记录属于不同的计划或步骤版本。");
  const result = environmentObject(data.result, ["snapshot_id","snapshot_sha256","bytes","snapshot"]);
  const value = environmentObject(result.snapshot, ["schema_version","scope","snapshot_id","command_sha256","case_binding","plan_sha256","observed_at_utc","observed","resources","installed_wheel","manifest_source_commit","declared_requirements","supported_combination_count","unverified","live_compatibility_checked","is_execution_attempt","real_client_result","ready_for_user_acceptance"]);
  const operation = session.operations[0], event = session.events.find(item => item.operation_id === operation?.operation_id && item.state === "completed");
  if (value.schema_version !== 1 || value.scope !== "workbench_host_environment_snapshot" || result.snapshot_id !== session.snapshot_id || value.snapshot_id !== result.snapshot_id || !operation || operation.state !== "completed" || operation.operation_id !== value.snapshot_id || (requestId !== null && operation.request_id !== requestId) || value.command_sha256 !== operation.command_sha256 || !/^[0-9a-f]{64}$/.test(value.command_sha256) || !/^[0-9a-f]{64}$/.test(result.snapshot_sha256) || !Number.isSafeInteger(result.bytes) || result.bytes <= 0 || result.bytes > 32768 || event?.event_type !== "environment_snapshot_captured" || event.evidence?.snapshot_id !== result.snapshot_id || event.evidence?.snapshot_sha256 !== result.snapshot_sha256 || event.evidence?.bytes !== result.bytes) throw new Error("环境原件与本步完成记录不一致。");
  const bindingKeys = ["ledger_id","case_session_id","case_id","plan_sha256","binding_sha256","ledger_identity_sha256"];
  const binding = environmentObject(value.case_binding, bindingKeys);
  if (bindingKeys.some(key => binding[key] !== session[key]) || value.plan_sha256 !== session.plan_sha256 || ["live_compatibility_checked","is_execution_attempt","real_client_result","ready_for_user_acceptance"].some(key => value[key] !== false) || JSON.stringify(value.unverified) !== JSON.stringify(["client","character","map","display","supported_combination"])) throw new Error("环境记录的归属或未验证范围已变化。");
  const observed = environmentObject(value.observed, ["os","python","package"]);
  for (const [group, keys] of Object.entries({os:["system","release","version","machine"],python:["implementation","version"],package:["name","version","fingerprint_sha256"]})) {
    const fields = environmentObject(observed[group], keys);
    if (keys.some(key => fields[key] !== null && typeof fields[key] !== "string")) throw new Error("环境记录的系统或运行包字段无效。");
  }
  const resources = environmentObject(value.resources, ["observed_at_utc","scope","logical_cpu_count","physical_memory_total_bytes","workspace_free_bytes"]);
  if (resources.scope !== "workbench_host_snapshot_not_compatibility_or_reservation" || resources.observed_at_utc !== value.observed_at_utc || typeof value.observed_at_utc !== "string" || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z$/.test(value.observed_at_utc) || Number.isNaN(Date.parse(value.observed_at_utc))) throw new Error("环境记录的保存时间或资源范围无效。");
  const sources = {logical_cpu_count:["os.cpu_count"],physical_memory_total_bytes:["windows:GlobalMemoryStatusEx.ullTotalPhys","linux:sysconf.SC_PHYS_PAGES*SC_PAGE_SIZE","unavailable"],workspace_free_bytes:["shutil.disk_usage(active_workspace).free"]};
  for (const [key, allowed] of Object.entries(sources)) {
    const reading = environmentObject(resources[key], ["value","source","unavailable_reason"]);
    if (!allowed.includes(reading.source)) throw new Error("环境资源来源无法核对。");
    if (reading.value === null) {
      if (reading.unavailable_reason !== (reading.source === "unavailable" ? "unsupported_platform" : "counter_unavailable")) throw new Error("缺失的环境资源不能当作已取得。");
    } else if (reading.unavailable_reason !== null || reading.source === "unavailable" || (key === "logical_cpu_count" ? !Number.isSafeInteger(reading.value) || reading.value < 1 || reading.value > 1000000 : typeof reading.value !== "string" || !/^(0|[1-9]\d{0,19})$/.test(reading.value) || BigInt(reading.value) >= 2n ** 64n || (key === "physical_memory_total_bytes" && BigInt(reading.value) === 0n))) throw new Error("环境资源读数类型无效。");
  }
  environmentObject(value.declared_requirements, ["minimum_supported_windows_environment","minimum_free_storage","installation_permissions","installation_network_requirement"]);
  if (value.supported_combination_count !== null && (!Number.isSafeInteger(value.supported_combination_count) || value.supported_combination_count < 0 || value.supported_combination_count > 1000000)) throw new Error("支持组合数量无效。");
  if (value.installed_wheel === null) {
    if (value.manifest_source_commit !== null) throw new Error("缺少安装原件，不能显示已核对的源码来源。");
  } else {
    const wheel = environmentObject(value.installed_wheel, ["name","sha256","bytes"]);
    if (typeof wheel.name !== "string" || !/^[A-Za-z0-9_][A-Za-z0-9_.+-]*\.whl$/.test(wheel.name) || !/^[0-9a-f]{64}$/.test(wheel.sha256) || !Number.isInteger(wheel.bytes) || wheel.bytes <= 0 || wheel.bytes > 2 ** 53 || !/^[0-9a-f]{40}$/.test(value.manifest_source_commit)) throw new Error("安装来源字段无法核对。");
  }
  return data;
}
function renderAcceptanceEnvironment() {
  const visible = acceptanceCaseId === "UA02" && acceptanceDetail?.submission?.storage_schema_version === 2 && acceptanceCaseSupported();
  show("acceptance-environment", visible);
  show("acceptance-environment-facts", false);
  el("acceptance-environment-runtime").replaceChildren(); acceptanceList("acceptance-environment-requirements", []);
  text("acceptance-environment-json", ""); text("acceptance-environment-unverified", "");
  el("acceptance-environment-status").classList.remove("error");
  if (!visible) return;
  const session = acceptanceCaseSession, operation = session?.operations[0];
  text("acceptance-environment-capture", operation && ["requested","unknown"].includes(operation.state) ? "核对已登记结果" : "记录本次环境");
  text("acceptance-environment-status", !session ? "请先明确建立或选择本步环境会话。建立会话不会记录新的环境读数。" : !operation ? "尚未记录。点击上方按钮后，只为这个会话读取一次本机环境。" : ["requested","unknown"].includes(operation.state) ? "已有请求尚未确认完成。核对只读取这个请求已登记的结果，不会重新采样。" : operation.state === "failed" ? "本次记录未完成，失败记录保留。需要再次记录时，请建立新会话。" : "已有固定环境记录；正在核对保存的原件，不读取新的环境信息。");
  const result = acceptanceEnvironmentResult;
  if (!result || !session || result.snapshot.case_binding.case_session_id !== session.case_session_id || result.snapshot.case_binding.ledger_id !== acceptanceLedgerId) return;
  const data = result.snapshot, {os, python, package:pkg} = data.observed;
  const rows = [["保存时间（UTC）", data.observed_at_utc], ["操作系统", [os.system, os.release].filter(Boolean).join(" ")],
    ["系统版本 / 构建号", os.version], ["系统报告的架构", os.machine],
    ["系统逻辑处理器数", environmentResourceText(data.resources.logical_cpu_count)],
    ["系统物理内存总量", environmentResourceText(data.resources.physical_memory_total_bytes, true)],
    ["工作目录所在磁盘可用空间", environmentResourceText(data.resources.workspace_free_bytes, true)],
    ["工作台 Python", [python.implementation, python.version].filter(Boolean).join(" ")],
    ["工作台软件包", [pkg.name, pkg.version].filter(Boolean).join(" ")], ["本地源文件与资源摘要", pkg.fingerprint_sha256],
    ["已核对的安装 wheel", data.installed_wheel?.name], ["安装清单声明的源码提交", data.manifest_source_commit]];
  for (const [label, value] of rows) {
    const row = acceptanceNode("div"); row.append(acceptanceNode("dt", label), acceptanceNode("dd", value || "未取得")); el("acceptance-environment-runtime").append(row);
  }
  const labels = {minimum_supported_windows_environment:"最低 Windows 环境",minimum_free_storage:"可用空间",installation_permissions:"安装权限",installation_network_requirement:"安装联网条件"};
  acceptanceList("acceptance-environment-requirements", Object.entries(labels).map(([key, label]) => label + " · " + (data.declared_requirements[key] === null ? "记录时的计划尚未声明" : (typeof data.declared_requirements[key] === "string" ? data.declared_requirements[key] : JSON.stringify(data.declared_requirements[key])) + "（计划声明，尚未核验）")));
  text("acceptance-environment-unverified", (data.supported_combination_count === null ? "记录时的支持清单未登记。" : "记录时的计划登记了 " + data.supported_combination_count + " 个支持组合。") + "实际客户端、角色、地图、显示设置和支持组合匹配均未核验。记录不代表兼容性、性能资格或验收通过。");
  text("acceptance-environment-json", pretty(result));
  text("acceptance-case-session-status", "已关联保存的环境记录。请核对下方固定内容；它只提供本步骤的部分证据。");
  text("acceptance-environment-status", "已读取保存于 " + data.observed_at_utc + " 的固定记录。仅提供本步骤的部分证据；需要新读数时请建立新会话。");
  show("acceptance-environment-facts", true);
}
function applyAcceptanceEnvironment(data, expected, requestId = null) {
  const checked = validateAcceptanceEnvironment(data, expected, requestId);
  acceptanceCaseSession = checked.case_session;
  acceptanceCaseSessions = acceptanceCaseSessions.map(item => item.case_session_id === checked.case_session.case_session_id ? checked.case_session : item);
  acceptanceEnvironmentResult = checked.result;
  el("acceptance-confirm").checked = false;
  renderAcceptanceCaseSession();
}
async function readAcceptanceEnvironment(session, current) {
  if (!session || session.adapter !== "environment_snapshot_v1" || !session.snapshot_id) return;
  const result = await api(acceptanceCaseBase(session.ledger_id, session.case_session_id) + "/environment-snapshot");
  if (!current() || acceptanceCaseSession?.case_session_id !== session.case_session_id) return;
  applyAcceptanceEnvironment(result, session);
}
async function captureAcceptanceEnvironment() {
  updateAcceptanceControls(); if (el("acceptance-environment-capture").disabled) return;
  const session = validateAcceptanceCase(acceptanceCaseSession, acceptanceLedgerId, acceptanceCaseSession.case_session_id, "UA02");
  const operation = session.operations[0], request = ++acceptanceCaseRequestRevision;
  const body = {request_id:operation?.request_id || acceptanceRequestId(),expected_case_revision:session.revision,confirmed:true};
  const current = () => request === acceptanceCaseRequestRevision && activeView === "acceptance" && acceptanceCaseId === "UA02" && acceptanceLedgerId === session.ledger_id && acceptanceCaseSession?.case_session_id === session.case_session_id;
  acceptanceCaseBusy = true; acceptanceDraftEdited(); acceptanceEnvironmentResult = null; renderAcceptanceEnvironment();
  text("acceptance-environment-status", operation ? "正在核对这一次请求已登记的结果；不会重新读取主机环境…" : "正在为当前会话记录一次本机环境…");
  try {
    const result = await api(acceptanceCaseBase(session.ledger_id, session.case_session_id) + "/environment-snapshot", body);
    if (!current()) return;
    applyAcceptanceEnvironment(result, session, body.request_id);
  } catch (error) {
    if (current()) {
      acceptanceNeedsRefresh = true; acceptanceError(error, "acceptance-environment-status");
      if (error.status !== 409) text("acceptance-environment-status", "本次请求的结果尚未确认。请重新读取记录并核对已有操作；不会自动再次记录环境。");
    }
  } finally { if (current()) { acceptanceCaseBusy = false; updateAcceptanceControls(); } }
}
function renderAcceptanceHistory() {
  const history = acceptanceDetail?.ledger.history || [], container = el("acceptance-history");
  container.replaceChildren(); text("acceptance-history-count", history.length);
  if (!history.length) { container.append(acceptanceNode("p", "尚无提交记录。全部用户步骤仍为未执行。", "field-help")); return; }
  for (const entry of [...history].reverse()) {
    const article = acceptanceNode("article", "", "acceptance-history-entry"), header = document.createElement("header");
    header.append(acceptanceNode("strong", entry.item_id), acceptanceNode("span", entry.kind === "user_observation" ? "用户观察 · 未作验证结论" : entry.kind === "user" ? "历史用户选择" : "开发方记录"),
      acceptanceBadge(entry.status, entry.kind === "user_observation" ? acceptanceObservationLabel(entry) : entry.choice || (entry.status === "passed" ? "已登记通过" : undefined)),
      acceptanceNode("time", acceptanceDate(entry.recorded_at_utc || entry.created_at_utc)));
    article.append(header);
    if (entry.note) article.append(acceptanceNode("p", entry.note));
    if (entry.failure) article.append(acceptanceNode("p", "保留的失败：" + entry.failure.message));
    article.append(acceptanceNode("p", "第 " + entry.revision + " 条记录 · " + (entry.evidence?.length || 0) + " 份关联证据", "field-help"));
    if (entry.kind === "user_observation") article.append(acceptanceNode("p", "保存时：" + (acceptanceAssociationNames[entry.case_snapshot?.association_status || entry.association_status || "observation_only"] || "仅用户观察，证据状态单独记录") + (acceptanceDetail.ledger.evidence_issues?.some(issue => issue.revision === entry.revision) ? "。当前证据不可核验，原观察保留。" : ""), "field-help"));
    container.append(article);
  }
}
function chooseAcceptanceCase(id) {
  acceptanceCaseId = id;
  const ledger = acceptanceDetail?.ledger;
  const item = ledger?.plan_snapshot.user_cases.find(row => row.id === id);
  if (!item) return;
  const current = ledger.user_cases.find(row => row.id === id);
  el("acceptance-steps").querySelectorAll("button").forEach(button => {
    if (button.dataset.caseId === id) button.setAttribute("aria-current", "step"); else button.removeAttribute("aria-current");
  });
  text("acceptance-case-id", id); text("acceptance-case-title", item.title);
  const badge = acceptanceBadge(acceptanceDisplayStatus(current), acceptanceObservationLabel(current));
  el("acceptance-case-state").className = badge.className; text("acceptance-case-state", badge.textContent);
  if (current?.effective_status === "evidence_unverified" && !acceptanceIsObservation(current)) text("acceptance-case-state", "证据待核对");
  text("acceptance-case-action", item.user_action); text("acceptance-case-expected", item.expected_and_pass);
  acceptanceList("acceptance-case-blocking", item.blocking_observations || []);
  acceptanceList("acceptance-case-records", item.automatic_records || []);
  el("acceptance-choice").value = current?.choice || "未执行";
  el("acceptance-note").value = ""; el("acceptance-confirm").checked = false;
  el("acceptance-evidence-list").querySelectorAll("input").forEach(input => { input.checked = false; });
  updateAcceptanceControls();
  loadAcceptanceCaseSessions().catch(fail);
}
function renderAcceptanceDetail(data) {
  if (acceptanceLedgerId !== data.ledger.ledger_id) { acceptanceCaseRequestRevision++; acceptanceCaseSession = null; acceptanceCaseSessions = []; }
  acceptanceDetail = data; acceptanceLedgerId = data.ledger.ledger_id;
  acceptanceNeedsRefresh = false;
  show("acceptance-detail", true); show("acceptance-empty", false);
  const historical = data.submission.plan_matches_current === false;
  text("acceptance-record-label", "记录 " + acceptanceLedgerId.slice(0, 8) + " · 创建于 " + acceptanceDate(data.ledger.created_at_utc) + (historical ? " · 历史计划，只读" : ""));
  el("acceptance-record-status").classList.remove("error");
  text("acceptance-record-status", historical ? "已读取这份记录当时的完整计划和 " + data.ledger.history.length + " 条历史。可查看与导出；当前计划的新结果请另建记录。" : "已读取保存的计划和 " + data.ledger.history.length + " 条历史。所有结果均保留原始状态。");
  const issues = data.ledger.evidence_issues || [];
  show("acceptance-evidence-issues", issues.length > 0);
  text("acceptance-evidence-issues", issues.length ? issues.length + " 处证据已变化或不可读取。原用户观察仍保留，证据状态单独标示；相关证据需重新核对。" : "");
  text("acceptance-detail-json", pretty(data.ledger));
  const savedRuns = data.saved_run_evidence?.runs || [];
  show("acceptance-saved-runs", savedRuns.length > 0);
  text("acceptance-saved-run-count", savedRuns.length);
  const savedRunList = el("acceptance-saved-run-list"); savedRunList.replaceChildren();
  for (const run of savedRuns) {
    const item = acceptanceNode("article", "", "acceptance-history-entry");
    item.append(acceptanceNode("strong", (run.attempt_id || run.job_id || "未知任务").slice(0, 12)),
      acceptanceNode("p", savedRunProducerLabel(run.producer) + " · " + savedRunResultLabel(run.result?.status || run.state)),
      acceptanceNode("p", savedRunScopeLabel(run.producer), "field-help"),
      acceptanceNode("p", run.evidence_availability === "invalid" ? "登记收据仍保留，但当前副本不可用：" + (run.evidence_error || "字节变化") : (run.state === "registered" ? "manifest 已固定；仅被动读取已存字节" : "证据登记尚未完成：" + (run.error || run.state)), "field-help"));
    savedRunList.append(item);
  }
  const steps = el("acceptance-steps"); steps.replaceChildren();
  for (const item of data.ledger.user_cases) {
    const button = document.createElement("button"); button.type = "button"; button.className = "acceptance-step"; button.dataset.caseId = item.id;
    const title = acceptanceNode("span", "", "acceptance-step-title");
    title.append(acceptanceNode("span", item.id, "acceptance-step-id"), document.createTextNode(item.title));
    button.append(title, acceptanceBadge(acceptanceDisplayStatus(item), item.effective_status === "evidence_unverified" && !acceptanceIsObservation(item) ? "证据待核对" : acceptanceObservationLabel(item)));
    if (item.effective_status === "evidence_unverified" && acceptanceIsObservation(item)) button.append(acceptanceBadge("evidence_unverified", "证据待核对"));
    button.addEventListener("click", () => { if (!acceptanceBusy) chooseAcceptanceCase(item.id); }); steps.append(button);
  }
  text("acceptance-case-count", data.ledger.user_cases.length);
  const evidenceList = el("acceptance-evidence-list"); evidenceList.replaceChildren();
  for (const evidence of data.submission.evidence || []) evidenceList.append(acceptanceNode("p", evidence.label + (evidence.available ? " · " + evidence.bytes + " 字节" : " · 已变化或不可读取"), "field-help"));
  show("acceptance-evidence-empty", !data.submission.evidence?.length);
  renderAcceptanceContext(); renderAcceptanceDeveloperPlan(); renderAcceptanceHistory();
  const selectedCase = data.ledger.user_cases.some(row => row.id === acceptanceCaseId) ? acceptanceCaseId : data.ledger.user_cases[0]?.id;
  if (selectedCase) chooseAcceptanceCase(selectedCase);
}
function updateAcceptanceControls() {
  const submission = acceptanceDetail?.submission, blocked = acceptanceBusy || acceptanceNeedsRefresh || acceptanceCaseBusy;
  el("acceptance-refresh").disabled = acceptanceBusy;
  el("acceptance-create").disabled = acceptanceBusy || !acceptanceCatalog;
  el("acceptance-select").disabled = acceptanceBusy || !(acceptanceCatalog?.ledgers?.length);
  const canRecord = submission?.observation_schema_version === 2 && Boolean(submission.can_record_observation) && !blocked;
  for (const id of ["acceptance-choice", "acceptance-note", "acceptance-confirm"]) el(id).disabled = !canRecord;
  el("acceptance-evidence-fieldset").disabled = true;
  el("acceptance-steps").querySelectorAll("button").forEach(button => { button.disabled = acceptanceBusy; });
  const choice = el("acceptance-choice").value;
  el("acceptance-submit").disabled = !canRecord || !el("acceptance-confirm").checked || !["未执行","符合","不符合","无法判断"].includes(choice);
  el("acceptance-export").disabled = blocked || !acceptanceDetail || Boolean(acceptanceDetail.ledger.evidence_issues.length);
  el("owned-route-evidence-import").disabled = acceptanceBusy || !el("owned-route-evidence-path").value.trim();
  el("owned-route-evidence-path").disabled = acceptanceBusy;
  const reasons = submission?.observation_reasons || [];
  text("acceptance-submission-status", acceptanceNeedsRefresh ? "请先重新读取最新记录。" : !submission?.can_record_observation ?
    reasons.join(" ") || "这份旧记录当前只读；可查看并导出，需完成明确的副本迁移后才能保存新版用户观察。" :
    "只保存你的实际观察，四种选择都可以不写说明。软件证据单独关联；选择符合不等于已验证通过，也不会开放正式验收。" + (choice === "未执行" && acceptanceCaseSession ? " 本条未执行不附带会话证据，既有会话与失败历史仍保留。" : ""));
  const supportsCase = acceptanceCaseSupported();
  el("acceptance-case-start").disabled = blocked || !supportsCase || !submission?.can_start_case_session;
  el("acceptance-case-open").disabled = blocked || !acceptanceCaseSession || acceptanceCaseId !== "UA12";
  el("acceptance-case-refresh").disabled = blocked || !supportsCase;
  el("acceptance-case-session-select").disabled = blocked || !supportsCase || !acceptanceCaseSessions.length;
  const capture = acceptanceCaseSession?.operations.find(operation => operation.action === "capture_environment");
  el("acceptance-environment-capture").disabled = blocked || !supportsCase || acceptanceCaseId !== "UA02" || !acceptanceCaseSession || !submission?.can_start_case_session || Boolean(capture && !["requested","unknown"].includes(capture.state));
  const page = acceptanceCatalog?.pagination;
  el("acceptance-prev-page").disabled = acceptanceBusy || !page || page.offset === 0;
  el("acceptance-next-page").disabled = acceptanceBusy || !page || page.offset + page.limit >= page.total;
}
function acceptanceDraftEdited() { el("acceptance-confirm").checked = false; updateAcceptanceControls(); }
function clearAcceptanceDisplay() {
  acceptanceDetail = null;
  for (const id of ["acceptance-detail", "acceptance-overview", "acceptance-developer-section", "acceptance-plan-only"]) show(id, false);
}
async function readAcceptanceDetail(id, request) {
  acceptanceLedgerId = id; clearAcceptanceDisplay(); updateAcceptanceControls();
  const data = await api("acceptance/ledgers/" + encodeURIComponent(id));
  if (!acceptanceCurrent(request, id)) return;
  renderAcceptanceDetail(data);
}
async function loadAcceptance(preferredId = acceptanceLedgerId) {
  const request = ++acceptanceRequestRevision; acceptanceBusy = true; acceptanceNeedsRefresh = false;
  clearAcceptanceDisplay(); el("acceptance-confirm").checked = false;
  updateAcceptanceControls(); text("acceptance-status", "正在读取本地计划、记录和证据状态…");
  el("acceptance-status").classList.remove("error");
  try {
    const data = await api("acceptance?offset=" + acceptanceOffset + "&limit=20");
    if (request !== acceptanceRequestRevision || activeView !== "acceptance") return;
    acceptanceCatalog = data; acceptanceLoaded = true;
    const select = el("acceptance-select"); select.replaceChildren();
    for (const row of data.ledgers) {
      select.append(new Option(acceptanceDate(row.created_at_utc) + " · " + row.ledger_id.slice(0, 8) + (row.plan_matches_current ? "" : " · 历史计划，只读"), row.ledger_id));
    }
    const selectedId = data.ledgers.some(row => row.ledger_id === preferredId) ? preferredId :
      (data.ledgers.find(row => row.plan_matches_current === true) || data.ledgers[0])?.ledger_id;
    if (!data.ledgers.length) select.append(new Option("暂无本地记录", ""));
    if (selectedId) select.value = selectedId;
    acceptanceLedgerId = selectedId || "";
    show("acceptance-empty", !selectedId);
    text("acceptance-status", "统一验收尚未开放。可查阅完整计划和已有记录，当前不要求你进行测试。");
    renderAcceptanceContext(); renderAcceptanceDeveloperPlan();
    const page = data.pagination;
    show("acceptance-pages", page.total > page.limit);
    text("acceptance-page-label", "第 " + (page.total ? page.offset + 1 : 0) + "–" + Math.min(page.offset + page.limit, page.total) + " 条，共 " + page.total + " 条");
    if (selectedId) await readAcceptanceDetail(selectedId, request);
  } catch (error) { if (request === acceptanceRequestRevision) acceptanceError(error, "acceptance-status"); }
  finally { if (request === acceptanceRequestRevision) { acceptanceBusy = false; updateAcceptanceControls(); } }
}
async function selectAcceptanceLedger() {
  const id = el("acceptance-select").value, request = ++acceptanceRequestRevision;
  if (!id) return;
  acceptanceBusy = true; acceptanceNeedsRefresh = false; acceptanceCaseId = "";
  el("acceptance-confirm").checked = false;
  try { await readAcceptanceDetail(id, request); }
  catch (error) { if (acceptanceCurrent(request, id)) acceptanceError(error, "acceptance-status"); }
  finally { if (request === acceptanceRequestRevision) { acceptanceBusy = false; updateAcceptanceControls(); } }
}
async function createAcceptanceLedger() {
  if (acceptanceBusy || !acceptanceCatalog) return;
  const request = ++acceptanceRequestRevision; acceptanceBusy = true; updateAcceptanceControls();
  try {
    const data = await api("acceptance/ledgers", {});
    if (request !== acceptanceRequestRevision || activeView !== "acceptance") return;
    acceptanceOffset = 0; acceptanceCaseId = "";
    await loadAcceptance(data.ledger.ledger_id);
  } catch (error) { if (request === acceptanceRequestRevision) acceptanceError(error, "acceptance-status"); }
  finally { if (request === acceptanceRequestRevision) { acceptanceBusy = false; updateAcceptanceControls(); } }
}
async function importOwnedRouteEvidence() {
  const routePath = el("owned-route-evidence-path").value.trim();
  if (!routePath || acceptanceBusy) return;
  const request = ++acceptanceRequestRevision; acceptanceBusy = true; updateAcceptanceControls();
  text("owned-route-evidence-status", "正在被动核对并固定原始字节…");
  try {
    const registration = await api("owned-route-evidence/import", {route_path:routePath});
    if (request !== acceptanceRequestRevision || activeView !== "acceptance") return;
    text("owned-route-evidence-status", "已登记 " + registration.attempt_id.slice(0, 12) + "；未执行路线、重放或输入。");
    acceptanceBusy = false;
    await loadAcceptance(acceptanceLedgerId);
  } catch (error) {
    if (request === acceptanceRequestRevision) acceptanceError(error, "owned-route-evidence-status");
  } finally {
    if (request === acceptanceRequestRevision) { acceptanceBusy = false; updateAcceptanceControls(); }
  }
}
async function submitAcceptanceResult() {
  updateAcceptanceControls();
  if (el("acceptance-submit").disabled || !acceptanceDetail) return;
  const id = acceptanceLedgerId, caseId = acceptanceCaseId, request = ++acceptanceRequestRevision;
  const selectedSession = el("acceptance-choice").value === "未执行" ? null : acceptanceCaseSession;
  const body = {schema_version:2,case_id:caseId, choice:el("acceptance-choice").value, note:el("acceptance-note").value.trim(),
    user_confirmed:el("acceptance-confirm").checked === true, expected_revision:acceptanceDetail.ledger.revision,
    case_session_id:selectedSession?.case_session_id || null,expected_case_revision:selectedSession?.revision ?? null};
  acceptanceBusy = true; updateAcceptanceControls();
  try {
    if (selectedSession) {
      const current = validateAcceptanceCase(await api(acceptanceCaseBase(id, selectedSession.case_session_id)), id, selectedSession.case_session_id, caseId);
      if (!acceptanceCurrent(request, id)) return;
      acceptanceCaseSession = current;
      if (current.revision !== selectedSession.revision) {
        acceptanceCaseSessions = acceptanceCaseSessions.map(item => item.case_session_id === current.case_session_id ? current : item);
        el("acceptance-confirm").checked = false; renderAcceptanceCaseSession();
        text("acceptance-case-session-status", "本步软件记录已有更新。请先核对最新会话，再重新确认；尚未保存本次观察。");
        return;
      }
    }
    const data = await api("acceptance/ledgers/" + encodeURIComponent(id) + "/user-observations", body);
    if (!acceptanceCurrent(request, id)) return;
    renderAcceptanceDetail(data);
    text("acceptance-record-status", caseId + " 的用户观察已保存。自动证据另列，未生成验证通过结论；原有记录和失败历史保持可查。");
  } catch (error) { if (acceptanceCurrent(request, id)) acceptanceError(error); }
  finally { if (request === acceptanceRequestRevision) { acceptanceBusy = false; updateAcceptanceControls(); } }
}
function safeAcceptanceDownload(path) {
  if (typeof path !== "string" || !/^\/api\/acceptance\/exports\/[A-Za-z0-9_-]+$/.test(path)) throw new Error("导出地址不属于本地验收服务。");
  return path;
}
async function exportAcceptanceRecord() {
  if (el("acceptance-export").disabled || !acceptanceDetail) return;
  const id = acceptanceLedgerId, request = ++acceptanceRequestRevision, revision = acceptanceDetail.ledger.revision;
  acceptanceBusy = true; el("acceptance-confirm").checked = false; updateAcceptanceControls();
  try {
    const result = await api("acceptance/ledgers/" + encodeURIComponent(id) + "/exports", {expected_revision:revision});
    if (!acceptanceCurrent(request, id)) return;
    const link = acceptanceNode("a", "下载已生成的记录", "acceptance-export-link");
    link.href = safeAcceptanceDownload(result.download_url); link.download = result.filename;
    text("acceptance-record-status", "记录已在本机生成，保留完整计划和历史；证据素材另由本地反馈流程选择。");
    el("acceptance-record-status").append(document.createElement("br"), link); link.click();
  } catch (error) { if (acceptanceCurrent(request, id)) acceptanceError(error); }
  finally { if (request === acceptanceRequestRevision) { acceptanceBusy = false; updateAcceptanceControls(); } }
}
bind("acceptance-refresh", "click", () => loadAcceptance());
bind("acceptance-create", "click", createAcceptanceLedger);
bind("acceptance-select", "change", selectAcceptanceLedger);
bind("acceptance-form", "submit", submitAcceptanceResult);
bind("acceptance-choice", "change", acceptanceDraftEdited);
bind("acceptance-note", "input", acceptanceDraftEdited);
bind("acceptance-confirm", "change", updateAcceptanceControls);
bind("acceptance-export", "click", exportAcceptanceRecord);
bind("acceptance-case-start", "click", startAcceptanceCaseSession);
bind("acceptance-case-open", "click", openAcceptanceCaseSession);
bind("acceptance-case-session-select", "change", selectAcceptanceCaseSession);
bind("acceptance-case-refresh", "click", () => { acceptanceDraftEdited(); return loadAcceptanceCaseSessions(); });
bind("acceptance-environment-capture", "click", captureAcceptanceEnvironment);
bind("owned-route-evidence-path", "input", updateAcceptanceControls);
bind("owned-route-evidence-import", "click", importOwnedRouteEvidence);
bind("acceptance-prev-page", "click", () => { acceptanceOffset = Math.max(0, acceptanceOffset - 20); return loadAcceptance(""); });
bind("acceptance-next-page", "click", () => { acceptanceOffset += 20; return loadAcceptance(""); });

const feedbackKindNames = {png:"图片", text:"文字记录", json:"结构化记录", jsonl:"逐行记录"};
function savedRunProducerLabel(producer) {
  return {workbench_offline_run:"离线工作台（合成）", owned_live_route_execution:"项目自有路线（合成）"}[producer?.kind] || "来源未登记";
}
function savedRunResultLabel(status) {
  return {completed:"目标完成", taken_over:"已接管", failed:"目标失败", stopped:"已停止", finished:"已执行", registered:"已登记", error:"登记失败"}[status] || status || "结果未知";
}
function savedRunScopeLabel(producer) {
  return "来源范围：" + (producer?.scope || "未知") + "；" + (producer?.real_client_result === false ? "非真实客户端结果，不代表用户验收。" : "真实客户端归属尚未确认，不代表用户验收。");
}
function renderFeedbackSelectedRun() {
  const id = el("feedback-saved-run-select").value;
  const run = feedbackInventory?.saved_run_evidence?.runs?.find(item => (item.attempt_id || item.job_id) === id);
  text("feedback-saved-run-scope", run ? savedRunProducerLabel(run.producer) + " · " + savedRunScopeLabel(run.producer) : "尚未选择已登记的任务尝试。");
}
function renderFeedbackProjectionHistory() {
  const projections = feedbackInventory?.saved_run_projections || [], container = el("feedback-projection-list");
  container.replaceChildren();
  show("feedback-projection-history", projections.length > 0);
  text("feedback-projection-count", projections.length);
  for (const projection of projections) {
    const item = acceptanceNode("article", "", "acceptance-history-entry"); item.dataset.projectionId = projection.projection_id;
    const title = acceptanceNode("header");
    title.append(acceptanceNode("strong", savedRunProducerLabel(projection.producer) + " · " + projection.attempt_id.slice(0, 12)));
    item.append(title, acceptanceNode("p", savedRunScopeLabel(projection.producer), "field-help"));
    const requested = projection.trace?.requested, returned = projection.trace?.returned_range;
    if (requested && returned) {
      item.append(acceptanceNode("p", "轨迹从第 " + requested.offset + " 行起请求最多 " + requested.limit + " 行；实际读取第 " + returned.start + "–" + returned.end_exclusive + " 行（从 0 编号，结束行不含）。"));
    }
    const screenshots = projection.screenshots || [], list = acceptanceNode("ul", "", "acceptance-list");
    for (const frame of screenshots) {
      const row = acceptanceNode("li", "截图 " + frame.sequence + "：" + (frame.available === true ? "已保存，已加入候选素材。" : frame.reason === "not_saved" ? "原任务未保存（not_saved），未加入截图，未使用邻帧替代。" : "不可用（" + (frame.reason || "原因未说明") + "），未加入截图。"));
      row.dataset.frameSequence = String(frame.sequence); row.dataset.available = String(frame.available === true); list.append(row);
    }
    if (screenshots.length) item.append(list); else item.append(acceptanceNode("p", "本次未请求截图。", "field-help"));
    item.append(acceptanceNode("p", "以上来自固定保存的关联记录；加入候选素材后，仍需逐份选择、预览和确认导出。", "field-help"));
    container.append(item);
  }
}
function feedbackRecordingSessions() { return feedbackInventory?.recording_evidence?.sessions || []; }
function feedbackRecordingFrame(sourceId) {
  for (const projection of feedbackInventory?.recording_projections || []) {
    const frame = projection.frames.find(item => item.source_id === sourceId);
    if (frame) return {projection, frame};
  }
  return null;
}
function feedbackDecimal(value) {
  if (typeof value !== "string" || !/^-?\d+$/.test(value)) throw new Error("录像时间或源帧号缺少精确十进制记录，请重新读取。");
  return value;
}
function feedbackTimingLabel(timing) {
  if (timing?.accuracy === "source_pts" && timing.video_clock) {
    return "原始 PTS（source_pts）· 时基 " + timing.video_clock.numerator + "/" + timing.video_clock.denominator + " 秒/刻度。PTS 按原始整数保留，毫秒仅作辅助显示。";
  }
  if (timing?.accuracy === "nominal_fps_only") return "仅名义帧率时间（nominal_fps_only）· " + timing.fps + " 帧/秒。没有原始 PTS，不能视为精确视频时间。";
  return "时间精度尚未确认。";
}
function feedbackFrameLabel(frame, timing) {
  return "原片源帧 " + feedbackDecimal(frame.source_frame_index) + " · 会话内第 " + frame.sequence + " 帧 · " + feedbackDecimal(frame.timestamp_ms) + " ms · " + (timing?.accuracy === "source_pts" ? "PTS " + feedbackDecimal(frame.pts) : "无原始 PTS（仅名义时间）");
}
function feedbackTimingTable(frames, timing, files = null) {
  const wrapper = acceptanceNode("div", "", "feedback-timing-table-wrap"), table = acceptanceNode("table", "", "feedback-timing-table");
  table.append(acceptanceNode("caption", "原片源帧与当前已导入会话内帧分别保留；所有序号均从 0 开始。"));
  const head = document.createElement("thead"), heading = document.createElement("tr");
  for (const name of ["会话内帧", "原片源帧", "原始 PTS", "会话时间（ms）", ...(files ? ["实际输出文件"] : [])]) {
    const cell = acceptanceNode("th", name); cell.setAttribute("scope", "col"); heading.append(cell);
  }
  head.append(heading); table.append(head);
  const body = document.createElement("tbody");
  for (const frame of frames) {
    const row = document.createElement("tr"); row.dataset.sourceId = frame.source_id; row.dataset.sequence = String(frame.sequence);
    for (const value of [frame.sequence, feedbackDecimal(frame.source_frame_index), timing?.accuracy === "source_pts" ? feedbackDecimal(frame.pts) : "无（仅名义时间）", feedbackDecimal(frame.timestamp_ms)]) row.append(acceptanceNode("td", value));
    if (files) row.append(acceptanceNode("td", files.get(frame.source_id).archive_path, "feedback-output-name"));
    body.append(row);
  }
  table.append(body); wrapper.append(table); return wrapper;
}
function renderFeedbackRecordingSession(reset = false) {
  const session = feedbackRecordingSessions().find(item => item.session_id === el("feedback-recording-select").value);
  if (!session) { text("feedback-recording-scope", "尚未选择已登记的录像会话。"); return; }
  if (reset) { el("feedback-recording-start").value = "0"; el("feedback-recording-count").value = String(Math.min(3, session.frame_count)); }
  el("feedback-recording-start").max = String(session.frame_count - 1);
  text("feedback-recording-scope", session.label + " · 当前已导入 " + session.frame_count + " 帧 · 原片起始帧 " + feedbackDecimal(session.source_start_frame) + "\n" + feedbackTimingLabel(session.timing) + "\n保存录像只证明已有画面，不是本软件执行任务的结果，也不代表用户验收。");
}
function renderFeedbackRecordingHistory() {
  const projections = feedbackInventory?.recording_projections || [], list = el("feedback-recording-projection-list"); list.replaceChildren();
  show("feedback-recording-history", projections.length > 0); text("feedback-recording-projection-count", projections.length);
  for (const projection of projections) {
    const article = acceptanceNode("article", "", "acceptance-history-entry"); article.dataset.recordingProjectionId = projection.projection_id;
    const range = projection.selected_range, title = document.createElement("header");
    title.append(acceptanceNode("strong", "录像 " + projection.session_id.slice(0, 12) + " · 会话内第 " + range.start + "–" + range.end_exclusive + " 帧（结束帧不含）"));
    article.append(title, acceptanceNode("p", feedbackTimingLabel(projection.timing), "field-help"), feedbackTimingTable(projection.frames, projection.timing));
    article.append(acceptanceNode("p", "本段固定保存 " + projection.selected_frame_count + " 帧；当前已导入会话中，此前 " + projection.omitted_before + " 帧、此后 " + projection.omitted_after + " 帧未纳入本段。尚未自动加入任何反馈内容。", "field-help"));
    list.append(article);
  }
}
function feedbackRecordingSelections() {
  const selected = [];
  for (const projection of feedbackInventory?.recording_projections || []) {
    const frames = projection.frames.filter(frame => feedbackDrafts.get(frame.source_id)?.included);
    if (frames.length) selected.push({projection, frames});
  }
  return selected;
}
function renderFeedbackPreviewRecording(preview = null) {
  const context = preview?.manifest?.context?.recording_projection, container = el("feedback-preview-recording-frames");
  show("feedback-preview-recording", false); container.replaceChildren();
  text("feedback-preview-recording-scope", ""); text("feedback-preview-recording-omitted", "");
  if (!context) return;
  const files = new Map((preview.manifest.files || []).map(file => [file.source_id, file]));
  if (!Array.isArray(context.frames) || !context.frames.length || new Set(context.frames.map(frame => frame.source_id)).size !== context.frames.length || context.frames.some(frame => files.get(frame.source_id)?.media_type !== "image/png")) throw new Error("录像时间清单与实际输出 PNG 不一致，不能确认导出。");
  container.append(feedbackTimingTable(context.frames, context.timing, files));
  text("feedback-preview-recording-scope", "录像 " + context.session_id.slice(0, 12) + " · 本次实际输出 " + context.frames.length + " 帧。" + feedbackTimingLabel(context.timing));
  const omitted = context.omitted_ranges || [];
  text("feedback-preview-recording-omitted", omitted.length ? "当前已导入会话内未导出范围：" + omitted.map(range => "[" + range.start + ", " + range.end_exclusive + ")").join("、") + "。范围从 0 编号，结束帧不含；这些帧的 PNG 不在反馈包中，不代表原视频全长覆盖。" : "当前已导入会话全部帧均已明确选入本次输出，不代表原视频全长覆盖。");
  show("feedback-preview-recording", true);
}
function feedbackPracticeRoute(view) { return /^feedback\/practice\/([0-9a-f]{32})$/.exec(view)?.[1] || null; }
function feedbackOwnedRoute(view) { return /^feedback\/owned-desktop\/([0-9a-f]{32})$/.exec(view)?.[1] || null; }
function feedbackCaseRoute(view) {
  const match = /^feedback\/case\/([0-9a-f]{32})\/([0-9a-f]{32})$/.exec(view);
  return match ? {ledger_id:match[1],case_session_id:match[2]} : null;
}
function feedbackIsPractice() { return feedbackMode === "practice" || feedbackMode === "case"; }
function feedbackScopeKey() {
  if (feedbackMode === "owned_desktop") return "owned_desktop:" + feedbackOwnedId;
  return feedbackMode === "case" ? "case:" + feedbackCaseLedgerId + ":" + feedbackCaseSessionId : feedbackMode + ":" + (feedbackMode === "practice" ? feedbackPracticeId : feedbackLedgerId);
}
function feedbackBase() {
  if (feedbackMode === "owned_desktop") return "owned-desktop-practice/sessions/" + encodeURIComponent(feedbackOwnedId) + "/feedback";
  return feedbackMode === "case" ? acceptanceCaseBase(feedbackCaseLedgerId, feedbackCaseSessionId) : feedbackMode === "practice" ? "feedback-practice/sessions/" + encodeURIComponent(feedbackPracticeId) : "acceptance/ledgers/" + encodeURIComponent(feedbackLedgerId) + "/feedback";
}
const ownedFeedbackScope = "project_owned_native_desktop_visual_loop";
const ownedFeedbackHash = value => typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
const ownedFeedbackTime = value => typeof value === "string" && /^(0|[1-9][0-9]{0,29})$/.test(value);
const ownedFeedbackCountKeys = ["move", "cast", "frames", "unconfirmed", "capture_attempts"];
function validateOwnedFeedbackInventory(data, id) {
  const item = data?.owned_desktop, sources = data?.sources;
  if (data?.id !== id || !/^[0-9a-f]{32}$/.test(id) || item?.id !== id || !/^[0-9a-f]{32}$/.test(item.run_id || "") ||
      item.scope !== ownedFeedbackScope || !["manifest_sha256", "review_sha256", "projection_sha256"].every(key => ownedFeedbackHash(item[key])) ||
      !["prefix_saved", "stopped", "failed"].includes(item.result_status) ||
      !ownedFeedbackCountKeys.every(key => Number.isSafeInteger(item.counts?.[key]) && item.counts[key] >= 0) ||
      item.counts.move > 40 || item.counts.cast > 1 || item.counts.frames > 60 || item.counts.capture_attempts > 60 || item.counts.frames > item.counts.capture_attempts || item.counts.unconfirmed > 41 ||
      !Array.isArray(item.cast_effect_statuses) || item.cast_effect_statuses.length > 1 || item.cast_effect_statuses.some(value => !["SUCCESS", "LIKELY_SUCCESS", "UNKNOWN", "FAILED", "TIMEOUT"].includes(value)) ||
      data.scope !== ownedFeedbackScope || data.is_execution_attempt !== false || data.attempt_denominator_contribution !== 0 ||
      data.real_client_result !== false || data.ready_for_user_acceptance !== false || data.limits?.selected_sources !== 16 ||
      !Array.isArray(data.default_selections) || data.default_selections.length || !Array.isArray(sources) || sources.length > 61 ||
      new Set(sources.map(source => source.source_id)).size !== sources.length || sources.some(source =>
        !ownedFeedbackHash(source.source_id) || !ownedFeedbackHash(source.sha256) || !Number.isSafeInteger(source.bytes) || source.bytes < 0 || !["png", "json"].includes(source.kind))) {
    throw new Error("反馈素材与所选自有窗口练习不一致，请返回练习页重新核对。");
  }
  const frames = sources.filter(source => source.kind === "png"), reviews = sources.filter(source => source.kind === "json");
  if (reviews.length !== 1 || reviews[0].sha256 !== item.review_sha256 || frames.length !== item.counts.frames ||
      new Set(frames.map(frame => frame.frame_sequence)).size !== frames.length || frames.some(frame =>
        !Number.isSafeInteger(frame.frame_sequence) || frame.frame_sequence < 0 || frame.frame_sequence >= item.counts.frames ||
        !Number.isSafeInteger(frame.width) || frame.width < 1 || !Number.isSafeInteger(frame.height) || frame.height < 1 ||
        !ownedFeedbackTime(frame.capture_started_ns) || !ownedFeedbackTime(frame.captured_monotonic_ns) ||
        BigInt(frame.capture_started_ns) > BigInt(frame.captured_monotonic_ns))) {
    throw new Error("反馈原帧清单或原始采集时间无法核对，不能准备导出。");
  }
  return data;
}
async function loadFeedbackOwned() {
  const id = feedbackOwnedId, request = ++feedbackRequestRevision, scope = feedbackScopeKey();
  feedbackSourceRevision++; feedbackLedgerId = ""; feedbackPracticeId = ""; feedbackBusy = true; clearFeedbackWorkspace();
  text("feedback-record-label", "自有窗口练习 · " + id.slice(0, 8));
  text("feedback-owned-scope", "正在核对这次已结束练习的保存素材…");
  text("feedback-status", "正在读取已明确准备的原帧与公开记录；不会重新执行练习。");
  updateFeedbackControls();
  try {
    const data = await api(feedbackBase()); if (!feedbackCurrent(request, scope)) return;
    feedbackInventory = validateOwnedFeedbackInventory(data, id); feedbackLoaded = true;
    const item = data.owned_desktop;
    text("feedback-owned-scope", "所选练习 " + id.slice(0, 8) + " · 保存原帧 " + item.counts.frames + " 张 · 移动 " + item.counts.move + " 次 · 施放 " + item.counts.cast + " 次。" + (item.cast_effect_statuses.includes("UNKNOWN") ? "施放的画面效果尚未确认。" : "效果以原记录为准。") + " 来源为软件自己的练习窗口。");
    show("feedback-empty", false); show("feedback-workspace", true); renderFeedbackSources();
    text("feedback-status", "已核对本次练习的候选素材，尚未选入任何内容。请逐份选择、遮挡并预览；最多选入 16 份。");
    el("feedback-status").classList.remove("error");
  } catch (error) { if (feedbackCurrent(request, scope)) feedbackError(error); }
  finally { if (feedbackCurrent(request, scope)) { feedbackBusy = false; updateFeedbackControls(); } }
}
function renderFeedbackPreviewOwned(preview = null) {
  show("feedback-preview-owned", false); el("feedback-preview-owned-assets").replaceChildren();
  text("feedback-preview-owned-scope", ""); text("feedback-preview-owned-omitted", "");
  if (!preview) return;
  const context = preview.manifest?.context;
  if (feedbackMode !== "owned_desktop") {
    if (context?.context_scope === "owned_desktop_feedback_only") throw new Error("预览来源不属于当前反馈记录。");
    return;
  }
  validateOwnedFeedbackInventory(feedbackInventory, feedbackOwnedId);
  const original = feedbackInventory.owned_desktop, item = context?.owned_desktop;
  const keys = ["id", "run_id", "scope", "manifest_sha256", "review_sha256", "projection_sha256", "result_status"];
  if (context?.context_scope !== "owned_desktop_feedback_only" || context.is_execution_attempt !== false || context.attempt_denominator_contribution !== 0 ||
      context.real_client_result !== false || context.ready_for_user_acceptance !== false || !item || keys.some(key => item[key] !== original[key]) ||
      !ownedFeedbackCountKeys.every(key => item.counts?.[key] === original.counts[key]) ||
      JSON.stringify(item.cast_effect_statuses) !== JSON.stringify(original.cast_effect_statuses) || !Array.isArray(item.selected_assets) ||
      item.selected_assets.length < 1 || item.selected_assets.length > 16 || !Array.isArray(item.omitted_frame_sequences) || typeof item.review_selected !== "boolean") {
    throw new Error("预览清单与本次练习的原始记录不一致，不能确认导出。");
  }
  const manifestFiles = preview.manifest.files;
  if (!/^[0-9a-f]{32}$/.test(preview.preview_id || "") || !ownedFeedbackHash(preview.preview_sha256) ||
      !Array.isArray(manifestFiles) || manifestFiles.length !== item.selected_assets.length ||
      new Set(manifestFiles.map(file => file.source_id)).size !== manifestFiles.length ||
      new Set(manifestFiles.map(file => file.file_id)).size !== manifestFiles.length ||
      new Set(manifestFiles.map(file => file.archive_path)).size !== manifestFiles.length || manifestFiles.some(file =>
        !/^file-[0-9]{4}$/.test(file.file_id || "") || !["png", "json"].includes(file.kind) ||
        file.archive_path !== "evidence/" + file.file_id + "." + file.kind ||
        file.media_type !== (file.kind === "png" ? "image/png" : "application/json") ||
        !ownedFeedbackHash(file.source_id) || !ownedFeedbackHash(file.source_sha256) || !ownedFeedbackHash(file.sha256) ||
        !Number.isSafeInteger(file.source_bytes) || file.source_bytes < 0 || !Number.isSafeInteger(file.bytes) || file.bytes < 1)) {
    throw new Error("预览文件身份、摘要或打包路径缺失或重复，不能确认导出。");
  }
  const files = new Map(manifestFiles.map(file => [file.source_id, file]));
  const sources = new Map(feedbackInventory.sources.map(source => [source.source_id, source]));
  const fileKeys = ["file_id", "archive_path", "source_id", "source_sha256", "source_bytes", "kind", "media_type", "bytes", "sha256"];
  if (!Array.isArray(preview.files) || preview.files.length !== files.size ||
      new Set(preview.files.map(file => file.source_id)).size !== files.size ||
      preview.files.some(file => !files.has(file.source_id) || fileKeys.some(key => file[key] !== files.get(file.source_id)[key]))) {
    throw new Error("预览显示的文件与打包清单不一致，不能确认导出。");
  }
  if (files.size !== item.selected_assets.length || new Set(item.selected_assets.map(asset => asset.source_id)).size !== files.size ||
      item.selected_assets.some(asset => {
        const source = sources.get(asset.source_id), file = files.get(asset.source_id);
        return !source || !file || asset.kind !== source.kind || file.kind !== source.kind || file.source_sha256 !== source.sha256 || file.source_bytes !== source.bytes ||
          (source.kind === "png" ? asset.frame_sequence !== source.frame_sequence || asset.capture_started_ns !== source.capture_started_ns || asset.captured_monotonic_ns !== source.captured_monotonic_ns :
            asset.frame_sequence !== null || asset.capture_started_ns !== null || asset.captured_monotonic_ns !== null);
      })) throw new Error("预览的原帧对应关系与实际输出文件不一致。");
  const selected = new Set(item.selected_assets.filter(asset => asset.kind === "png").map(asset => asset.frame_sequence));
  const omitted = Array.from({length:original.counts.frames}, (_, index) => index).filter(sequence => !selected.has(sequence));
  if (JSON.stringify(item.omitted_frame_sequences) !== JSON.stringify(omitted) || item.review_selected !== item.selected_assets.some(asset => asset.kind === "json")) {
    throw new Error("预览未选范围与实际选择不一致，不能确认导出。");
  }
  const rows = el("feedback-preview-owned-assets");
  for (const asset of item.selected_assets) {
    const file = files.get(asset.source_id), row = acceptanceNode("p", (asset.kind === "png" ? "原帧 " + asset.frame_sequence : "公开动作记录（仅所选字段）") + " → " + file.archive_path, "field-help");
    row.dataset.sourceId = asset.source_id; rows.append(row);
  }
  text("feedback-preview-owned-scope", "自有窗口练习 " + feedbackOwnedId.slice(0, 8) + " · 实际输出 " + files.size + " 份素材。" + (original.cast_effect_statuses.includes("UNKNOWN") ? "原记录的施放效果仍为未确认（UNKNOWN）。" : "保留原记录的效果判定。"));
  text("feedback-preview-owned-omitted", (omitted.length ? "未纳入的已保存原帧：" + omitted.join("、") + "。" : "本次练习保存的原帧均已纳入输出。") + (item.review_selected ? "公开动作记录只包含逐项选中的字段。" : "公开动作记录未加入本次输出。"));
  show("feedback-preview-owned", true);
}
function feedbackCurrent(request, scope = feedbackScopeKey()) {
  return request === feedbackRequestRevision && activeView === "feedback" && scope === feedbackScopeKey();
}
function feedbackPracticeAsset(sourceId) { return feedbackPracticeSession?.example?.assets.find(asset => asset.source_id === sourceId); }
function feedbackPracticeEvents(ids, example = feedbackPracticeSession?.example) {
  return (ids || []).map(id => example?.events.find(event => event.event_id === id)?.label || id).join("、");
}
function renderFeedbackCase() {
  const scoped = feedbackMode === "case";
  show("feedback-case-panel", scoped);
  if (!scoped) return;
  text("feedback-case-scope", "仅关联记录 " + feedbackCaseLedgerId.slice(0, 8) + " 的 UA12，会话 " + feedbackCaseSessionId.slice(0, 8) + "。演练仍使用公开自制素材，不运行实际客户端，不创建任务尝试。");
  text("feedback-case-status", feedbackCaseDetail ? (acceptanceAssociationNames[feedbackCaseDetail.association_status] || "软件记录待核对") + "。生成、导出和 ZIP 响应分别记录；服务准备响应不能证明浏览器已经保存。" : "正在核对明确指定的本步会话…");
}
function feedbackCaseWriteBody(body) {
  if (feedbackMode !== "case") return body;
  validateAcceptanceCase(feedbackCaseDetail, feedbackCaseLedgerId, feedbackCaseSessionId);
  return {...body,request_id:acceptanceRequestId(),expected_case_revision:feedbackCaseDetail.revision};
}
function feedbackCaseResult(data, request, scope) {
  if (feedbackMode !== "case") return data;
  if (!feedbackCurrent(request, scope)) return null;
  const session = validateAcceptanceCase(data?.case_session, feedbackCaseLedgerId, feedbackCaseSessionId);
  if (!data.result) throw new Error("本步操作缺少实际业务结果。");
  feedbackCaseDetail = session; feedbackPracticeId = session.practice_id || ""; renderFeedbackCase();
  return data.result;
}
function returnFromFeedbackCase() {
  if (feedbackMode !== "case") return;
  acceptanceLedgerId = feedbackCaseLedgerId; acceptanceCaseId = "UA12";
  acceptanceCaseSelections.set(acceptanceLedgerId + ":UA12", feedbackCaseSessionId);
  el("acceptance-confirm").checked = false;
  location.hash = "acceptance";
}
async function loadFeedbackCase() {
  const request = ++feedbackRequestRevision, scope = feedbackScopeKey(), ledgerId = feedbackCaseLedgerId, sessionId = feedbackCaseSessionId;
  feedbackSourceRevision++; feedbackLedgerId = ""; feedbackPracticeId = ""; feedbackCaseDetail = null; feedbackBusy = true; clearFeedbackWorkspace();
  renderFeedbackCase(); text("feedback-record-label", "UA12 · 本步反馈演练"); text("feedback-status", "正在读取明确指定的本步会话…"); updateFeedbackControls();
  try {
    const data = await api(acceptanceCaseBase(ledgerId, sessionId)); if (!feedbackCurrent(request, scope)) return;
    feedbackCaseDetail = validateAcceptanceCase(data, ledgerId, sessionId); feedbackPracticeId = data.practice_id || "";
    renderFeedbackCase();
    if (feedbackPracticeId) { await loadFeedbackPractice(); return; }
    feedbackLoaded = true; text("feedback-status", "本步会话已建立，尚未开始样例。先查看下方公开范围，再明确开始；不会自动选用其他演练。");
    text("feedback-empty", "本会话还没有演练素材。开始后只关联这一份本步会话。");
    text("feedback-practice-status", "请先查看公开样例范围，再明确开始本步演练。");
  } catch (error) { if (feedbackCurrent(request, scope)) feedbackError(error); }
  finally { if (feedbackCurrent(request, scope)) { feedbackBusy = false; updateFeedbackControls(); } }
}
function renderFeedbackPracticeMode() {
  const practice = feedbackIsPractice(), scoped = feedbackMode === "case", owned = feedbackMode === "owned_desktop";
  show("feedback-practice-panel", !owned); show("feedback-owned-panel", owned);
  show("feedback-practice-leave", practice); show("feedback-practice-include-all", practice);
  show("feedback-choose-ledger", !practice && !owned);
  text("feedback-practice-boundary", scoped ? "本步演练只使用随包自制素材，不读取你的游戏或录像。软件操作仅关联上方明确指定的 UA12 会话；不会写成用户观察、任务尝试或验收通过。当前不要求你进行测试。" : "没有已有失败，也可使用随软件提供的自制素材熟悉反馈流程。演练不会读取你的游戏或录像，不创建任务尝试、验收账本或成绩。当前不要求你进行测试。");
  text("feedback-source-mode-description", owned ? "这些候选素材对应所选自有窗口练习的原帧与公开动作记录。重新读取会清空未保存的选择和遮挡，不会重新执行练习。" : scoped ? "本步会话中的素材、预览和导出相互绑定。重新读取会清空未保存的选择和遮挡；返回本步后才能另行记录用户观察。" : practice ? "独立演练仅使用随包自制素材，不读取你的游戏或录像，不创建验收账本、任务尝试或成绩。重新读取会清空未保存的选择和遮挡。" : "这里只处理已有证据，不会采集画面、运行模型或重新执行任务。当前不要求你提交反馈。");
  text("feedback-selection-help", practice ? "仅在你明确开始公开样例后准备允许的选择；刷新不恢复勾选，当前选择可调整。" : "所有素材默认不加入。只有明确勾选的内容才会进入预览。");
  renderFeedbackCase();
}
function closeFeedbackPracticeCatalog() {
  feedbackPracticeCatalogRevision++; feedbackPracticeCatalogBusy = false;
  show("feedback-practice-catalog", false); updateFeedbackControls();
}
function renderFeedbackPracticeExample() {
  const example = feedbackPracticeCatalog?.examples.find(item => item.example_id === el("feedback-practice-select").value);
  text("feedback-practice-title", example?.title || "暂无可用演练样例"); text("feedback-practice-description", example?.description || "");
  const assets = el("feedback-practice-assets"), events = el("feedback-practice-events"); assets.replaceChildren(); events.replaceChildren();
  for (const asset of example?.assets || []) assets.append(acceptanceNode("li", asset.label + " · " + (feedbackKindNames[asset.kind] || asset.kind)));
  for (const event of example?.events || []) {
    const frame = example.assets.find(asset => asset.asset_id === event.frame_asset_id);
    events.append(acceptanceNode("li", event.label + (frame ? " → " + frame.label : "")));
  }
  updateFeedbackControls();
}
async function showFeedbackPracticeCatalog() {
  if (feedbackBusy) return;
  const request = ++feedbackPracticeCatalogRevision, viewRequest = feedbackRequestRevision;
  feedbackPracticeCatalogBusy = true;
  text("feedback-practice-status", "正在核对随包自制样例的固定范围…"); el("feedback-practice-status").classList.remove("error");
  updateFeedbackControls();
  const current = () => activeView === "feedback" && request === feedbackPracticeCatalogRevision && viewRequest === feedbackRequestRevision;
  try {
    const catalog = await api("feedback-practice"); if (!current()) return;
    if (!Array.isArray(catalog.examples) || catalog.examples.some(example => example.scope !== "self_authored_feedback_practice" || !Array.isArray(example.assets) || !Array.isArray(example.events))) throw new Error("样例范围不完整，请重新读取。");
    feedbackPracticeCatalog = catalog;
    const select = el("feedback-practice-select"); select.replaceChildren();
    for (const example of catalog.examples) select.append(new Option(example.title, example.example_id));
    select.value = catalog.examples[0]?.example_id || "";
    show("feedback-practice-catalog", true); renderFeedbackPracticeExample();
    text("feedback-practice-status", catalog.examples.length ? "请先查看固定素材和演示事件。只有明确开始后，才会准备" + (feedbackMode === "case" ? "本步演练素材。" : "独立演练草稿。") : "当前安装包没有可用演练样例。");
  } catch (error) {
    if (current()) { text("feedback-practice-status", "样例未载入：" + error.message); el("feedback-practice-status").classList.add("error"); }
  } finally { if (request === feedbackPracticeCatalogRevision) { feedbackPracticeCatalogBusy = false; updateFeedbackControls(); } }
}
function validateFeedbackPracticeInventory(data, practiceId) {
  if (data.practice_id !== practiceId || !/^[0-9a-f]{32}$/.test(practiceId) || data.scope !== "self_authored_feedback_practice" || Object.hasOwn(data, "ledger_id") || !Array.isArray(data.sources) || !Array.isArray(data.example?.assets) || !Array.isArray(data.example?.events) || !Array.isArray(data.default_selections)) throw new Error("演练会话与素材目录不一致，请重新读取。");
  const sources = new Map(data.sources.map(source => [source.source_id, source]));
  if (sources.size !== data.sources.length || new Set(data.example.assets.map(asset => asset.source_id)).size !== sources.size || data.example.assets.length !== sources.size || data.example.assets.some(asset => sources.get(asset.source_id)?.kind !== asset.kind)) throw new Error("演练来源与实际素材不一致，请重新读取。");
}
function applyFeedbackPracticeDefaults() {
  const data = feedbackPracticeSession;
  validateFeedbackPracticeInventory(data, feedbackPracticeId);
  const seen = new Set(), prepared = data.default_selections.map(selection => {
    const source = feedbackSource(selection.source_id);
    if (!source || seen.has(selection.source_id) || selection.expected_sha256 !== source.sha256) throw new Error("演练的默认范围与当前素材不一致，请重新读取。");
    seen.add(selection.source_id);
    if (source.kind === "json" && (!Array.isArray(selection.json_fields) || !selection.json_fields.length || selection.json_fields.some(field => !Number.isInteger(field.line) || field.line < 1 || typeof field.pointer !== "string"))) throw new Error("演练文字项不完整，请重新读取。");
    return {source, fields:(selection.json_fields || []).map(field => ({line:field.line, pointer:field.pointer}))};
  });
  for (const item of prepared) {
    const draft = feedbackDraft(item.source.source_id); draft.included = true;
    if (item.source.kind === "json") draft.json_fields = item.fields;
  }
  invalidateFeedbackPreview(); renderFeedbackSources();
  if (feedbackSourceDetail) renderFeedbackEditor();
  updateFeedbackControls();
}
function useAllFeedbackPracticeContent() {
  if (!feedbackIsPractice() || feedbackBusy || feedbackNeedsRefresh || !feedbackPracticeSession) return;
  try {
    applyFeedbackPracticeDefaults();
    text("feedback-status", "已明确加入全部允许的样例内容，保留现有遮挡。请检查图片与文字，重新生成预览后再确认。");
  } catch (error) { feedbackError(error); }
}
function clearFeedbackWorkspace() {
  feedbackLedgerRevision = null; feedbackInventory = null; feedbackDrafts = new Map(); feedbackSelectedSource = "";
  feedbackSourceDetail = null; feedbackImage = null; feedbackMaskPointer = null; feedbackNeedsRefresh = false;
  feedbackPracticeSession = null; feedbackLoaded = false; feedbackSourceLoading = false;
  invalidateFeedbackPreview(); closeFeedbackPracticeCatalog();
  show("feedback-workspace", false); show("feedback-empty", true); show("feedback-editor", false);
  show("feedback-saved-runs", false); el("feedback-saved-run-select").replaceChildren(); el("feedback-saved-run-select").value = "";
  show("feedback-recordings", false); el("feedback-recording-select").replaceChildren(); el("feedback-recording-select").value = "";
  show("feedback-source-recording", false); show("feedback-source-practice", false); show("feedback-source-owned", false);
  renderFeedbackRecordingSession(); renderFeedbackRecordingHistory(); renderFeedbackSelectedRun(); renderFeedbackProjectionHistory(); renderFeedbackPracticeMode();
  for (const id of ["feedback-status", "feedback-recording-status", "feedback-run-projection-status"]) el(id).classList.remove("error");
}
async function loadFeedbackPractice(provided = null, selectDefaults = false) {
  const practiceId = feedbackPracticeId, request = ++feedbackRequestRevision;
  feedbackSourceRevision++; feedbackLedgerId = ""; feedbackBusy = true; clearFeedbackWorkspace();
  const scope = feedbackScopeKey();
  text("feedback-record-label", feedbackMode === "case" ? "UA12 · 本步反馈演练" : "独立反馈演练"); text("feedback-status", "正在核对自制样例和本地演练会话…");
  text("feedback-empty", "仅加载本次演练的固定素材，不读取游戏或录像素材。"); updateFeedbackControls();
  try {
    const response = provided || await api(feedbackBase() + (feedbackMode === "case" ? "/feedback-practice" : "")); if (!feedbackCurrent(request, scope)) return;
    const data = provided ? response : feedbackCaseResult(response, request, scope);
    validateFeedbackPracticeInventory(data, practiceId);
    feedbackPracticeSession = data; feedbackInventory = data; feedbackLoaded = true;
    text("feedback-record-label", (feedbackMode === "case" ? "UA12 本步演练 · " : "反馈演练 · ") + data.example.title);
    text("feedback-practice-status", "自制演练：" + data.example.title + (feedbackMode === "case" ? "。软件记录仅关联当前明确的本步会话，不替代用户观察。" : "。本页只处理该样例；不会计入任务或验收结果。"));
    if (selectDefaults) applyFeedbackPracticeDefaults(); else renderFeedbackSources();
    const hasSources = data.sources.length > 0; show("feedback-workspace", hasSources); show("feedback-empty", !hasSources);
    text("feedback-status", selectDefaults ? "已按你的明确选择准备公开样例内容。请遮挡不希望保存的区域，逐份检查实际预览后再导出。" : "已恢复同一演练的固定素材。未保存的选择和遮挡已清空；可明确选用全部允许内容，或逐份选择。");
    renderFeedbackPracticeMode();
    if (hasSources) await selectFeedbackSource(data.sources[0].source_id, request);
  } catch (error) { if (feedbackCurrent(request, scope)) feedbackError(error); }
  finally { if (feedbackCurrent(request, scope)) { feedbackBusy = false; updateFeedbackControls(); } }
}
async function startFeedbackPractice() {
  updateFeedbackControls(); if (el("feedback-practice-start").disabled) return;
  const exampleId = el("feedback-practice-select").value, request = ++feedbackRequestRevision, scope = feedbackScopeKey();
  feedbackSourceRevision++; feedbackBusy = true; clearFeedbackWorkspace();
  text("feedback-status", feedbackMode === "case" ? "正在为当前 UA12 会话准备刚才明确选择的公开样例…" : "正在准备独立演练会话，仅使用刚才确认的公开样例…");
  text("feedback-practice-status", "正在准备演练素材…"); updateFeedbackControls();
  try {
    const response = await api(feedbackMode === "case" ? feedbackBase() + "/feedback-practice" : "feedback-practice/sessions", feedbackCaseWriteBody({example_id:exampleId, confirmed:true}));
    if (!feedbackCurrent(request, scope)) return;
    const data = feedbackCaseResult(response, request, scope);
    validateFeedbackPracticeInventory(data, data.practice_id);
    if (feedbackMode !== "case") { feedbackMode = "practice"; feedbackPracticeId = data.practice_id; location.hash = "feedback/practice/" + feedbackPracticeId; }
    await loadFeedbackPractice(data, true);
  } catch (error) { if (feedbackCurrent(request, scope)) feedbackError(error); }
  finally { if (feedbackCurrent(request, scope)) { feedbackBusy = false; updateFeedbackControls(); } }
}
function renderFeedbackPreviewPractice(preview = null) {
  const list = el("feedback-preview-practice-assets"); list.replaceChildren(); show("feedback-preview-practice", false);
  text("feedback-preview-practice-scope", ""); text("feedback-preview-practice-omitted", "");
  if (!preview) return;
  const context = preview.manifest?.context, practice = context?.practice, example = feedbackPracticeSession?.example;
  if (!feedbackIsPractice()) {
    if (context?.context_scope === "feedback_practice_only") throw new Error("演练预览不能用于本地记录素材。");
    return;
  }
  if (context?.context_scope !== "feedback_practice_only" || context.practice_id !== feedbackPracticeId || !practice || !example || practice.example_id !== example.example_id || practice.source_manifest_sha256 !== example.source_manifest_sha256 || practice.capture_sha256 !== example.capture_sha256) throw new Error("预览与当前演练来源不一致，不能确认导出。");
  const files = new Map((preview.manifest.files || []).map(file => [file.source_id, file]));
  if (!Array.isArray(practice.selected_assets) || !Array.isArray(practice.omitted_asset_ids) || !Array.isArray(practice.events) || files.size !== preview.manifest.files.length || new Set(practice.selected_assets.map(asset => asset.source_id)).size !== files.size || practice.selected_assets.length !== files.size || practice.selected_assets.some(asset => files.get(asset.source_id)?.media_type !== (asset.kind === "png" ? "image/png" : "application/json") || !example.assets.some(original => original.asset_id === asset.asset_id && original.source_id === asset.source_id))) throw new Error("演练范围与实际输出文件不一致，不能确认导出。");
  const rows = acceptanceNode("ul", "", "feedback-practice-output-list");
  for (const asset of practice.selected_assets) {
    const file = files.get(asset.source_id), original = example.assets.find(item => item.asset_id === asset.asset_id);
    const row = acceptanceNode("li"); row.dataset.practiceAssetId = asset.asset_id; row.dataset.sourceId = asset.source_id;
    row.append(acceptanceNode("strong", original.label + " → " + file.archive_path));
    row.append(acceptanceNode("span", asset.kind === "png" ? "实际输出图片；仅保留处理后的可见像素。" : "仅所选字段" + (Number.isInteger(file.transform?.selected_field_count) ? "（" + file.transform.selected_field_count + " 项）" : "") + "，不代表全文。"));
    if (asset.event_ids.length) row.append(acceptanceNode("span", " 来源关联：" + feedbackPracticeEvents(asset.event_ids, example) + "。这些关联只说明素材来源，不代表相关文字或画面全部已导出。"));
    rows.append(row);
  }
  list.append(rows);
  const environment = context.observed_environment || {};
  text("feedback-preview-practice-scope", "自制反馈演练 · " + example.title + "。演示事件不是真实操作，不计任务或用户验收结果。创建本次演练时实际观察的环境：" + [environment.operating_system, environment.architecture, environment.python_version ? "Python " + environment.python_version : "", environment.package_version ? "软件 " + environment.package_version : "软件版本未提供"].filter(Boolean).join(" · ") + "。");
  const omitted = practice.omitted_asset_ids.map(id => example.assets.find(asset => asset.asset_id === id)?.label || id);
  text("feedback-preview-practice-omitted", omitted.length ? "本次未加入的样例素材：" + omitted.join("、") + "。这些素材没有输出文件。" : "全部 " + example.assets.length + " 份样例素材均有输出；文字仍仅包含所选字段，不代表全文。");
  show("feedback-preview-practice", true);
}
function feedbackDraft(id = feedbackSelectedSource) {
  if (!feedbackDrafts.has(id)) feedbackDrafts.set(id, {included:false, rectangles:[], line_numbers:[], json_fields:[], redact_literals:[]});
  return feedbackDrafts.get(id);
}
function feedbackSource(id = feedbackSelectedSource) { return feedbackInventory?.sources.find(source => source.source_id === id); }
function clearFeedbackPreviewImage() {
  el("feedback-preview-image").removeAttribute("src");
  if (feedbackPreviewObjectUrl) URL.revokeObjectURL(feedbackPreviewObjectUrl);
  feedbackPreviewObjectUrl = "";
}
function invalidateFeedbackPreview(message = "选择已更新，请重新生成预览。") {
  feedbackPreviewRevision++; feedbackPreview = null; feedbackViewedFiles = new Set(); feedbackActiveFile = "";
  feedbackPreviewFileLoading = false; el("feedback-confirm").checked = false;
  clearFeedbackPreviewImage(); show("feedback-preview-section", false);
  renderFeedbackPreviewRecording(); renderFeedbackPreviewPractice(); renderFeedbackPreviewOwned();
  text("feedback-export-status", ""); text("feedback-preview-status", message);
}
function leaveFeedbackView() {
  feedbackRequestRevision++; feedbackSourceRevision++; feedbackLoaded = false;
  feedbackBusy = false; feedbackSourceLoading = false; feedbackMaskPointer = null;
  invalidateFeedbackPreview(); closeFeedbackPracticeCatalog(); updateFeedbackControls();
}
function feedbackError(error, target = "feedback-status") {
  el(target).classList.add("error");
  if (error.status === 409) {
    feedbackNeedsRefresh = true; invalidateFeedbackPreview();
    const message = "记录或素材已经变化。请重新读取并核对最新内容，再选择和生成预览；本次操作不会自动重试。";
    text(target, message); text("feedback-status", message); el("feedback-status").classList.add("error");
  } else text(target, "操作未完成：" + error.message);
  el("feedback-confirm").checked = false;
  updateFeedbackControls();
}
async function feedbackBytes(path) {
  const response = await fetch("/api/" + path, {cache:"no-store"});
  if (!response.ok) {
    let message = response.statusText;
    try { const data = await response.json(); message = typeof data.detail === "string" ? data.detail : pretty(data.detail); } catch { /* The server can reject before emitting JSON. */ }
    const error = new Error(message || String(response.status)); error.status = response.status; throw error;
  }
  return response;
}
async function feedbackDecodeImage(blob) {
  const url = URL.createObjectURL(blob), image = new Image();
  try {
    await new Promise((resolve, reject) => { image.onload = resolve; image.onerror = () => reject(new Error("图片无法读取。")); image.src = url; });
    return image;
  } finally { URL.revokeObjectURL(url); }
}
function renderFeedbackSources() {
  const container = el("feedback-sources"); container.replaceChildren();
  for (const source of feedbackInventory?.sources || []) {
    const row = acceptanceNode("div", "", "feedback-source-row"); row.dataset.sourceId = source.source_id;
    const include = document.createElement("input"); include.type = "checkbox"; include.checked = feedbackDraft(source.source_id).included;
    include.setAttribute("aria-label", "加入素材：" + source.local_label);
    include.addEventListener("change", () => {
      if (feedbackBusy || feedbackNeedsRefresh) return;
      feedbackDraft(source.source_id).included = include.checked;
      if (feedbackSelectedSource === source.source_id) el("feedback-include").checked = include.checked;
      feedbackDraftEdited();
    });
    const button = acceptanceNode("button", "", "feedback-source-open"); button.type = "button";
    if (source.source_id === feedbackSelectedSource) button.setAttribute("aria-current", "true");
    button.append(acceptanceNode("strong", source.local_label), acceptanceNode("small", (feedbackKindNames[source.kind] || source.kind) + " · " + source.bytes + " 字节"));
    const recordingFrame = feedbackRecordingFrame(source.source_id);
    if (recordingFrame) button.append(acceptanceNode("small", feedbackFrameLabel(recordingFrame.frame, recordingFrame.projection.timing)));
    const practiceAsset = feedbackPracticeAsset(source.source_id);
    if (practiceAsset) button.append(acceptanceNode("small", "自制演练 · " + practiceAsset.label));
    if (feedbackMode === "owned_desktop") button.append(acceptanceNode("small", source.kind === "png" ? "本次练习原帧 " + source.frame_sequence : "本次练习公开动作记录"));
    button.addEventListener("click", () => { if (!feedbackBusy && !feedbackNeedsRefresh) selectFeedbackSource(source.source_id).catch(fail); });
    row.append(include, button); container.append(row);
  }
  text("feedback-source-count", feedbackInventory?.sources.length || 0);
}
function feedbackDraftEdited() {
  invalidateFeedbackPreview(); updateFeedbackControls();
  text("feedback-status", "选择已更新。生成预览后，请核对每一份将要打包的文件。");
  el("feedback-status").classList.remove("error");
}
function updateFeedbackControls() {
  const blocked = feedbackBusy || feedbackNeedsRefresh, sources = feedbackInventory?.sources || [];
  const practice = feedbackIsPractice(), owned = feedbackMode === "owned_desktop", example = feedbackPracticeCatalog?.examples.find(item => item.example_id === el("feedback-practice-select").value);
  el("feedback-refresh").disabled = feedbackBusy || !(owned ? feedbackOwnedId : feedbackMode === "case" ? feedbackCaseSessionId : practice ? feedbackPracticeId : feedbackLedgerId);
  el("feedback-practice-show").disabled = owned || feedbackBusy || feedbackPracticeCatalogBusy;
  el("feedback-practice-select").disabled = feedbackBusy || feedbackPracticeCatalogBusy || !feedbackPracticeCatalog?.examples.length;
  el("feedback-practice-start").disabled = owned || feedbackBusy || feedbackPracticeCatalogBusy || !example || el("feedback-practice-catalog").classList.contains("hidden") || (feedbackMode === "case" && (!feedbackCaseDetail || Boolean(feedbackCaseDetail.practice_id) || feedbackNeedsRefresh));
  el("feedback-practice-cancel").disabled = feedbackBusy;
  el("feedback-practice-include-all").disabled = blocked || !practice || !feedbackPracticeSession?.default_selections.length;
  el("feedback-create-run-projection").disabled = blocked || practice || owned || !feedbackLedgerId || !el("feedback-saved-run-select").value;
  for (const id of ["feedback-saved-run-select", "feedback-trace-offset", "feedback-trace-limit", "feedback-frame-sequences"]) el(id).disabled = blocked || practice || !feedbackLedgerId || !el("feedback-saved-run-select").value;
  for (const id of ["feedback-recording-select", "feedback-recording-start", "feedback-recording-count", "feedback-recording-create"]) el(id).disabled = blocked || practice || !feedbackLedgerId || !el("feedback-recording-select").value;
  el("feedback-choose-ledger").disabled = feedbackBusy;
  el("feedback-sources").querySelectorAll("button, input").forEach(node => { node.disabled = blocked; });
  const editingDisabled = blocked || feedbackSourceLoading || !feedbackSourceDetail;
  for (const id of ["feedback-include", "feedback-literals", "feedback-mask-x", "feedback-mask-y", "feedback-mask-width", "feedback-mask-height", "feedback-mask-add"]) el(id).disabled = editingDisabled;
  el("feedback-field-list").querySelectorAll("input").forEach(input => { input.disabled = editingDisabled || input.dataset.blocked === "true"; });
  el("feedback-mask-list").querySelectorAll("button").forEach(button => { button.disabled = editingDisabled; });
  el("feedback-mask-clear").disabled = editingDisabled || !feedbackDrafts.get(feedbackSelectedSource)?.rectangles.length;
  let included = 0, incomplete = 0, masks = 0, selectedParts = 0;
  for (const source of sources) {
    const draft = feedbackDraft(source.source_id); if (!draft.included) continue;
    included++; masks += draft.rectangles.length; selectedParts += draft.line_numbers.length + draft.json_fields.length;
    if (source.kind !== "png" && !draft.line_numbers.length && !draft.json_fields.length) incomplete++;
  }
  text("feedback-selection-summary", included ? "已加入 " + included + " 份素材 · " + masks + " 处图片遮挡 · " + selectedParts + " 项文字内容" + (incomplete ? "；其中 " + incomplete + " 份文字素材还未选择具体内容。" : "。") : "尚未选择素材。每份素材均需明确勾选加入。");
  const recordings = feedbackRecordingSelections();
  show("feedback-recording-selection-note", recordings.length > 0);
  el("feedback-recording-selection-note").classList.toggle("error", recordings.length > 1);
  text("feedback-recording-selection-note", recordings.length > 1 ? "一次反馈只能包含一个录像帧段。请取消其他录像帧段的素材，再生成预览；其他任务证据可以一起保留。" : recordings.length ? "已选择本录像帧段中的 " + recordings[0].frames.length + " / " + recordings[0].projection.selected_frame_count + " 帧；其余帧未加入。实际导出范围会在预览中逐帧列明。" : "");
  if (owned && included > 16) text("feedback-selection-summary", "已选择 " + included + " 份素材，超过本次 16 份的上限。请取消部分素材后再生成预览。");
  el("feedback-generate").disabled = blocked || feedbackSourceLoading || !included || incomplete > 0 || recordings.length > 1 || (owned && included > 16);
  const files = feedbackPreview?.files || [], allViewed = files.length > 0 && files.every(file => feedbackViewedFiles.has(file.file_id));
  el("feedback-confirm").disabled = blocked || feedbackPreviewFileLoading || !allViewed;
  el("feedback-export").disabled = blocked || feedbackPreviewFileLoading || !allViewed || !el("feedback-confirm").checked;
  el("feedback-preview-files").querySelectorAll("button").forEach(button => { button.disabled = feedbackBusy || feedbackNeedsRefresh; });
  text("feedback-review-progress", feedbackViewedFiles.size + " / " + files.length + " 已打开");
}
async function loadFeedback() {
  if (feedbackMode === "owned_desktop") return loadFeedbackOwned();
  if (feedbackMode === "case") return loadFeedbackCase();
  if (feedbackMode === "practice") return loadFeedbackPractice();
  const previousAttempt = feedbackLedgerId === acceptanceLedgerId ? el("feedback-saved-run-select").value : "";
  const previousRecording = feedbackLedgerId === acceptanceLedgerId ? el("feedback-recording-select").value : "";
  const request = ++feedbackRequestRevision; feedbackSourceRevision++; feedbackLedgerId = acceptanceLedgerId;
  feedbackBusy = Boolean(feedbackLedgerId); clearFeedbackWorkspace();
  text("feedback-record-label", feedbackLedgerId ? "本地记录 " + feedbackLedgerId.slice(0, 8) : "尚未选择记录");
  text("feedback-status", feedbackLedgerId ? "正在核对所选记录和已有素材…" : "可使用上方的独立反馈演练样例；处理已有记录时，再到“本次验收”选择本地记录。当前不要求提交反馈。");
  text("feedback-empty", "选定记录后，可查看本机已经登记、允许用于反馈的素材。"); updateFeedbackControls();
  if (!feedbackLedgerId) { feedbackLoaded = true; return; }
  try {
    const [detail, inventory] = await Promise.all([api("acceptance/ledgers/" + encodeURIComponent(feedbackLedgerId)), api(feedbackBase())]);
    if (!feedbackCurrent(request)) return;
    feedbackLedgerRevision = detail.ledger.revision; feedbackInventory = inventory; feedbackLoaded = true;
    const recordingSessions = feedbackRecordingSessions(), recordingSelect = el("feedback-recording-select");
    for (const session of recordingSessions) recordingSelect.append(new Option(session.label + " · " + session.frame_count + " 帧 · " + (session.timing.accuracy === "source_pts" ? "原始 PTS" : "仅名义时间"), session.session_id));
    recordingSelect.value = recordingSessions.some(session => session.session_id === previousRecording) ? previousRecording : recordingSessions[0]?.session_id || "";
    show("feedback-recordings", recordingSessions.length > 0);
    renderFeedbackRecordingSession(recordingSelect.value !== previousRecording); renderFeedbackRecordingHistory();
    text("feedback-recording-status", inventory.recording_projections?.length ? "已恢复 " + inventory.recording_projections.length + " 段固定录像原帧；所选输出范围以生成后的预览清单为准。" : "选定范围后，关联到本地候选素材。这里不会自动选入反馈内容。");
    const savedRuns = (inventory.saved_run_evidence?.runs || []).filter(run => run.state === "registered" && run.evidence_availability !== "invalid");
    const savedRunSelect = el("feedback-saved-run-select"); savedRunSelect.replaceChildren();
    for (const run of savedRuns) savedRunSelect.append(new Option(savedRunProducerLabel(run.producer) + " · " + (run.attempt_id || run.job_id).slice(0, 12) + " · " + savedRunResultLabel(run.result?.status), run.attempt_id || run.job_id));
    savedRunSelect.value = savedRuns.some(run => (run.attempt_id || run.job_id) === previousAttempt) ? previousAttempt : (savedRuns[0]?.attempt_id || savedRuns[0]?.job_id || "");
    renderFeedbackSelectedRun(); renderFeedbackProjectionHistory();
    text("feedback-saved-run-count", savedRuns.length); show("feedback-saved-runs", savedRuns.length > 0);
    text("feedback-run-projection-status", inventory.saved_run_projection_ids?.length ? "已关联 " + inventory.saved_run_projection_ids.length + " 份已保存任务证据。" + (inventory.saved_run_projections?.length ? "实际读取范围和缺失截图说明保留在下方关联记录中。" : "当前服务未返回读取范围与截图明细。") : "尚未为这份记录关联任务证据。");
    renderFeedbackSources();
    const hasSources = inventory.sources.length > 0; show("feedback-workspace", hasSources); show("feedback-empty", !hasSources);
    const excluded = Number.isInteger(inventory.excluded_unsupported_sources) && inventory.excluded_unsupported_sources > 0 ? " 另有 " + inventory.excluded_unsupported_sources + " 份已登记证据的格式不在当前图片、文字和结构化记录范围内，未列入反馈素材。" : "";
    text("feedback-empty", "这份记录尚无可用于反馈的已保存素材。这里不会临时录制、重放或生成测试证据。" + excluded);
    text("feedback-status", (hasSources ? "已读取 " + inventory.sources.length + " 份已有素材，尚未加入任何内容。选择完成后再生成预览。" : "记录已读取；暂无可选择的反馈素材。当前不要求你采集或提交内容。") + excluded);
    if (hasSources) await selectFeedbackSource(inventory.sources[0].source_id, request);
  } catch (error) { if (feedbackCurrent(request)) feedbackError(error); }
  finally { if (feedbackCurrent(request)) { feedbackBusy = false; updateFeedbackControls(); } }
}
async function createSavedRunProjection() {
  if (feedbackMode !== "ledger" || feedbackBusy || feedbackNeedsRefresh || !feedbackLedgerId) return;
  const attempt = el("feedback-saved-run-select").value;
  const offsetText = el("feedback-trace-offset").value.trim(), limitText = el("feedback-trace-limit").value.trim();
  const offset = Number(offsetText), limit = Number(limitText);
  const rawFrames = el("feedback-frame-sequences").value.trim();
  const parts = rawFrames ? rawFrames.split(",").map(value => value.trim()) : [], frames = parts.map(Number);
  if (!attempt || !/^\d+$/.test(offsetText) || !/^\d+$/.test(limitText) || !Number.isSafeInteger(offset) || offset < 0 || !Number.isInteger(limit) || limit < 1 || limit > 64 || frames.length > 16 || !parts.every(value => /^\d+$/.test(value)) || !frames.every(value => Number.isInteger(value) && value >= 0 && value <= 999999) || new Set(frames).size !== frames.length) {
    text("feedback-run-projection-status", "请填写非负整数起始行、1–64 行，以及最多 16 个不重复且在 0–999999 范围内的截图序号。数值不能超过精确整数范围；逗号之间或末尾不能留空项。"); return;
  }
  const request = feedbackRequestRevision, scope = feedbackScopeKey();
  invalidateFeedbackPreview("正在关联已保存任务证据。完成后请重新选择、预览和确认。");
  feedbackBusy = true; updateFeedbackControls();
  text("feedback-run-projection-status", "正在关联尝试 " + attempt.slice(0, 12) + "：轨迹第 " + offset + " 行起最多 " + limit + " 行；" + (frames.length ? "请求截图 " + frames.join("、") : "未请求截图") + "。仅核对已保存字节…");
  try {
    const receipt = await api(feedbackBase() + "/saved-run-projections", {attempt_id:attempt, expected_revision:feedbackLedgerRevision, trace_offset:offset, trace_limit:limit, frame_sequences:frames});
    if (!feedbackCurrent(request, scope)) return;
    text("feedback-run-projection-status", "已关联固定投影 " + receipt.projection_id.slice(0, 12) + "；正在刷新可选素材。");
    feedbackBusy = false; await loadFeedback();
  } catch (error) { if (feedbackCurrent(request, scope)) feedbackError(error, "feedback-run-projection-status"); }
  finally { if (feedbackCurrent(request, scope)) { feedbackBusy = false; updateFeedbackControls(); } }
}
async function createRecordingProjection() {
  if (feedbackMode !== "ledger" || feedbackBusy || feedbackNeedsRefresh || !feedbackLedgerId) return;
  const sessionId = el("feedback-recording-select").value, session = feedbackRecordingSessions().find(item => item.session_id === sessionId);
  const startText = el("feedback-recording-start").value.trim(), countText = el("feedback-recording-count").value.trim();
  const start = Number(startText), count = Number(countText);
  if (!session || !/^\d+$/.test(startText) || !/^\d+$/.test(countText) || !Number.isSafeInteger(start) || start < 0 || !Number.isInteger(count) || count < 1 || count > 16 || start + count > session.frame_count) {
    text("feedback-recording-status", "请选择本会话内连续 1–16 帧。起点从 0 编号，末帧不能超出已保存范围。"); return;
  }
  const request = feedbackRequestRevision, scope = feedbackScopeKey();
  invalidateFeedbackPreview("正在关联已有录像帧。完成后请重新选择、预览和确认。");
  feedbackBusy = true; updateFeedbackControls();
  text("feedback-recording-status", "正在关联 " + session.label + " 的会话内第 " + start + "–" + (start + count) + " 帧（结束帧不含），只固定已有 PNG 和时间记录…");
  try {
    await api(feedbackBase() + "/recording-projections", {session_id:sessionId, expected_revision:feedbackLedgerRevision, start_sequence:start, frame_count:count});
    if (!feedbackCurrent(request, scope)) return;
    feedbackBusy = false; await loadFeedback();
  } catch (error) { if (feedbackCurrent(request, scope)) feedbackError(error, "feedback-recording-status"); }
  finally { if (feedbackCurrent(request, scope)) { feedbackBusy = false; updateFeedbackControls(); } }
}
async function selectFeedbackSource(id, request = feedbackRequestRevision) {
  const source = feedbackSource(id); if (!source) return;
  const selection = ++feedbackSourceRevision, scope = feedbackScopeKey();
  feedbackSelectedSource = id; feedbackSourceDetail = null; feedbackImage = null; feedbackMaskPointer = null; feedbackSourceLoading = true;
  show("feedback-editor", false); text("feedback-source-status", "正在读取本地素材…");
  el("feedback-source-status").classList.remove("error"); renderFeedbackSources(); updateFeedbackControls();
  const current = () => feedbackCurrent(request, scope) && selection === feedbackSourceRevision && id === feedbackSelectedSource;
  try {
    const suffix = "?expected_sha256=" + encodeURIComponent(source.sha256), sourcePath = feedbackBase() + "/sources/" + encodeURIComponent(id);
    const data = await api(sourcePath + suffix); if (!current()) return;
    if (source.kind === "png") {
      const response = await feedbackBytes(sourcePath + "/content" + suffix), blob = await response.blob();
      if (!current()) return;
      const image = await feedbackDecodeImage(blob); if (!current()) return;
      if (image.naturalWidth !== data.width || image.naturalHeight !== data.height) throw new Error("图片尺寸与保存记录不一致，请重新读取。");
      feedbackImage = image;
    }
    feedbackSourceDetail = data; renderFeedbackEditor();
    text("feedback-source-status", source.kind === "png" ? "原图仅在本机编辑。请遮挡不希望出现在反馈中的区域。" : "原记录仅在本机查看。只有勾选的内容会进入待检查的输出文件。");
  } catch (error) { if (current()) feedbackError(error, "feedback-source-status"); }
  finally { if (current()) { feedbackSourceLoading = false; updateFeedbackControls(); } }
}
function renderFeedbackEditor() {
  const source = feedbackSource(), draft = feedbackDraft(), data = feedbackSourceDetail;
  if (!source || !data) return;
  show("feedback-editor", true); show("feedback-image-editor", source.kind === "png"); show("feedback-text-editor", source.kind !== "png");
  text("feedback-source-label", source.local_label); el("feedback-include").checked = draft.included;
  const recordingFrame = feedbackRecordingFrame(source.source_id);
  show("feedback-source-recording", Boolean(recordingFrame));
  text("feedback-source-recording", recordingFrame ? feedbackFrameLabel(recordingFrame.frame, recordingFrame.projection.timing) + "\n" + feedbackTimingLabel(recordingFrame.projection.timing) : "");
  const practiceAsset = feedbackPracticeAsset(source.source_id);
  show("feedback-source-practice", Boolean(practiceAsset));
  text("feedback-source-practice", practiceAsset ? "自制演练素材 · " + practiceAsset.label + "。来源关联：" + (feedbackPracticeEvents(practiceAsset.event_ids) || "诊断说明") + "。演示事件不是真实操作；文字只会导出勾选的字段。" : "");
  show("feedback-source-owned", feedbackMode === "owned_desktop");
  text("feedback-source-owned", feedbackMode === "owned_desktop" ? source.kind === "png" ? "本次自有窗口练习的原帧 " + source.frame_sequence + "。只在预览输出中应用遮挡，原帧保持不变。" : "这次练习保存的公开动作记录。仅导出选中字段，尚未确认的效果保持未确认。" : "");
  if (source.kind === "png") { drawFeedbackImage(); renderFeedbackMasks(); return; }
  el("feedback-literals").value = draft.redact_literals.join("\n");
  const list = el("feedback-field-list"); list.replaceChildren();
  for (const item of data.fields || data.lines || []) {
    const isField = Object.hasOwn(item, "pointer"), row = acceptanceNode("label", "", "feedback-field-row" + (item.selectable ? "" : " feedback-field-blocked"));
    const input = document.createElement("input"); input.type = "checkbox"; input.dataset.blocked = String(!item.selectable); input.disabled = !item.selectable;
    input.checked = isField ? draft.json_fields.some(field => field.line === item.line && field.pointer === item.pointer) : draft.line_numbers.includes(item.line);
    const content = document.createElement("span");
    content.append(acceptanceNode("strong", "第 " + item.line + " 行" + (isField ? " · " + item.label : "")));
    content.append(acceptanceNode("code", item.selectable ? (isField ? JSON.stringify(item.value) : item.text) : "受保护内容 · 不会加入反馈"));
    input.addEventListener("change", () => {
      if (feedbackBusy || feedbackNeedsRefresh || !item.selectable) return;
      if (isField) {
        draft.json_fields = draft.json_fields.filter(field => field.line !== item.line || field.pointer !== item.pointer);
        if (input.checked) draft.json_fields.push({line:item.line, pointer:item.pointer});
      } else {
        draft.line_numbers = draft.line_numbers.filter(line => line !== item.line);
        if (input.checked) draft.line_numbers.push(item.line);
      }
      feedbackDraftEdited();
    });
    row.append(input, content); list.append(row);
  }
  if (!list.children.length) list.append(acceptanceNode("p", "没有可选择的文字内容。", "field-help"));
}
function drawFeedbackImage(extra = null) {
  if (!feedbackImage) return;
  const canvas = el("feedback-image-canvas"); canvas.width = feedbackImage.naturalWidth; canvas.height = feedbackImage.naturalHeight;
  const context = canvas.getContext("2d"); context.drawImage(feedbackImage, 0, 0);
  for (const rectangle of [...feedbackDraft().rectangles, ...(extra ? [extra] : [])]) {
    context.fillStyle = "#000"; context.fillRect(rectangle.x, rectangle.y, rectangle.width, rectangle.height);
    context.strokeStyle = "#e7b26a"; context.lineWidth = Math.max(1, canvas.width / 500);
    context.strokeRect(rectangle.x, rectangle.y, rectangle.width, rectangle.height);
  }
}
function renderFeedbackMasks() {
  const rectangles = feedbackDraft().rectangles, container = el("feedback-mask-list"); container.replaceChildren();
  text("feedback-mask-count", rectangles.length ? rectangles.length + " 处遮挡 · 图片 " + feedbackImage.naturalWidth + " × " + feedbackImage.naturalHeight + " 像素" : "尚未添加遮挡 · 图片 " + feedbackImage.naturalWidth + " × " + feedbackImage.naturalHeight + " 像素");
  rectangles.forEach((rectangle, index) => {
    const row = document.createElement("li"), button = acceptanceNode("button", "移除", "feedback-mask-remove"); button.type = "button";
    button.setAttribute("aria-label", "移除第 " + (index + 1) + " 处遮挡");
    button.addEventListener("click", () => {
      if (feedbackBusy || feedbackNeedsRefresh) return;
      rectangles.splice(index, 1); feedbackDraftEdited(); renderFeedbackMasks(); drawFeedbackImage(); updateFeedbackControls();
    });
    row.append(acceptanceNode("span", "X " + rectangle.x + "，Y " + rectangle.y + " · " + rectangle.width + " × " + rectangle.height), button); container.append(row);
  });
}
function feedbackCanvasPoint(event) {
  const canvas = el("feedback-image-canvas"), bounds = canvas.getBoundingClientRect();
  return {x:Math.max(0, Math.min(canvas.width, (event.clientX - bounds.left) * canvas.width / bounds.width)),
    y:Math.max(0, Math.min(canvas.height, (event.clientY - bounds.top) * canvas.height / bounds.height))};
}
function feedbackPointerRectangle(point) {
  const x = Math.floor(Math.min(feedbackMaskPointer.x, point.x)), y = Math.floor(Math.min(feedbackMaskPointer.y, point.y));
  return {x, y, width:Math.ceil(Math.max(feedbackMaskPointer.x, point.x)) - x, height:Math.ceil(Math.max(feedbackMaskPointer.y, point.y)) - y};
}
function addFeedbackRectangle(rectangle) {
  if (feedbackBusy || feedbackNeedsRefresh || !feedbackImage) return;
  if (!Object.values(rectangle).every(Number.isInteger) || rectangle.x < 0 || rectangle.y < 0 || rectangle.width < 1 || rectangle.height < 1 || rectangle.x + rectangle.width > feedbackImage.naturalWidth || rectangle.y + rectangle.height > feedbackImage.naturalHeight) {
    text("feedback-source-status", "遮挡区域需为图片范围内的整数像素，宽度和高度至少为 1。 "); return;
  }
  feedbackDraft().rectangles.push(rectangle); feedbackDraftEdited(); drawFeedbackImage(); renderFeedbackMasks(); updateFeedbackControls();
  text("feedback-source-status", "已添加遮挡。生成预览后，请核对实际图片中的覆盖范围。");
}
function feedbackSelections() {
  return (feedbackInventory?.sources || []).filter(source => feedbackDraft(source.source_id).included).map(source => {
    const draft = feedbackDraft(source.source_id), item = {source_id:source.source_id, expected_sha256:source.sha256};
    if (source.kind === "png") item.rectangles = draft.rectangles.map(rectangle => ({...rectangle}));
    else {
      if (source.kind === "text") item.line_numbers = [...draft.line_numbers]; else item.json_fields = draft.json_fields.map(field => ({...field}));
      item.redact_literals = [...draft.redact_literals];
    }
    return item;
  });
}
async function generateFeedbackPreview() {
  updateFeedbackControls(); if (el("feedback-generate").disabled) return;
  invalidateFeedbackPreview(); const request = feedbackRequestRevision, revision = feedbackPreviewRevision, scope = feedbackScopeKey();
  const selections = feedbackSelections(); feedbackBusy = true; updateFeedbackControls();
  text("feedback-status", "正在根据已选内容生成本地脱敏文件…"); el("feedback-status").classList.remove("error");
  try {
    const body = feedbackMode === "owned_desktop" ? {expected_projection_sha256:feedbackInventory.owned_desktop.projection_sha256,selections} : feedbackIsPractice() ? {selections} : {expected_revision:feedbackLedgerRevision, selections};
    const response = await api(feedbackBase() + "/previews", feedbackCaseWriteBody(body));
    if (!feedbackCurrent(request, scope) || revision !== feedbackPreviewRevision) return;
    const result = feedbackCaseResult(response, request, scope);
    if (!Array.isArray(result.files) || !result.files.length || !result.manifest) throw new Error("预览缺少实际文件或打包清单，不能导出。");
    if (feedbackMode === "owned_desktop" && (result.files.length !== selections.length ||
        JSON.stringify(result.files.map(file => file.source_id).sort()) !== JSON.stringify(selections.map(item => item.source_id).sort()))) {
      throw new Error("反馈预览包含未选内容或缺少所选素材，不能确认导出。");
    }
    renderFeedbackPreviewRecording(result); renderFeedbackPreviewPractice(result); renderFeedbackPreviewOwned(result);
    feedbackPreview = result; feedbackViewedFiles = new Set(); feedbackActiveFile = "";
    show("feedback-preview-section", true); text("feedback-preview-manifest", pretty(result.manifest));
    text("feedback-preview-status", "反馈包将包含 " + result.files.length + " 份处理后的文件和一份打包清单。请逐份打开检查，核对内容后再确认本地导出。");
    el("feedback-preview-status").classList.remove("error");
    text("feedback-status", "本地预览已生成。下面显示的是实际输出文件；尚未导出或发送。");
    renderFeedbackPreviewFiles(); await viewFeedbackPreviewFile(result.files[0].file_id);
  } catch (error) { if (feedbackCurrent(request, scope) && revision === feedbackPreviewRevision) feedbackError(error); }
  finally { if (feedbackCurrent(request, scope)) { feedbackBusy = false; updateFeedbackControls(); } }
}
function renderFeedbackPreviewFiles() {
  const container = el("feedback-preview-files"); container.replaceChildren();
  for (const file of feedbackPreview?.files || []) {
    const button = acceptanceNode("button", "", "feedback-preview-file"); button.type = "button"; button.dataset.fileId = file.file_id;
    button.append(acceptanceNode("strong", file.archive_path), acceptanceNode("span", feedbackViewedFiles.has(file.file_id) ? "已打开" : "待查看", "badge " + (feedbackViewedFiles.has(file.file_id) ? "success" : "cancelled")));
    if (file.file_id === feedbackActiveFile) button.setAttribute("aria-current", "true");
    button.addEventListener("click", () => { if (!feedbackBusy && !feedbackNeedsRefresh) viewFeedbackPreviewFile(file.file_id).catch(fail); }); container.append(button);
  }
}
async function viewFeedbackPreviewFile(id) {
  const preview = feedbackPreview, file = preview?.files.find(item => item.file_id === id); if (!file) return;
  const request = feedbackRequestRevision, revision = ++feedbackPreviewRevision, scope = feedbackScopeKey();
  feedbackActiveFile = id; feedbackPreviewFileLoading = true; el("feedback-confirm").checked = false;
  clearFeedbackPreviewImage(); show("feedback-preview-viewport", false); show("feedback-preview-image", false); show("feedback-preview-text", false);
  renderFeedbackPreviewFiles(); updateFeedbackControls(); text("feedback-preview-file-status", "正在读取实际输出文件…"); el("feedback-preview-file-status").classList.remove("error");
  const current = () => feedbackCurrent(request, scope) && revision === feedbackPreviewRevision && feedbackPreview === preview && id === feedbackActiveFile;
  try {
    const response = await feedbackBytes(feedbackBase() + "/previews/" + encodeURIComponent(preview.preview_id) + "/files/" + encodeURIComponent(id));
    if (!current()) return;
    if (file.media_type === "image/png") {
      const blob = await response.blob(); if (!current()) return;
      await feedbackDecodeImage(blob); if (!current()) return;
      feedbackPreviewObjectUrl = URL.createObjectURL(blob); el("feedback-preview-image").src = feedbackPreviewObjectUrl; show("feedback-preview-image", true);
    } else {
      const value = await response.text(); if (!current()) return;
      text("feedback-preview-text", value); show("feedback-preview-text", true);
    }
    feedbackViewedFiles.add(id); show("feedback-preview-viewport", true);
    text("feedback-preview-file-status", file.archive_path + " · " + file.bytes + " 字节 · 与将要打包的文件一致"); renderFeedbackPreviewFiles();
  } catch (error) { if (current()) feedbackError(error, "feedback-preview-file-status"); }
  finally { if (current()) { feedbackPreviewFileLoading = false; updateFeedbackControls(); } }
}
function safeFeedbackDownload(path, ledgerId) {
  const prefix = "/api/acceptance/ledgers/" + encodeURIComponent(ledgerId) + "/feedback/exports/";
  if (typeof path !== "string" || !path.startsWith(prefix) || !/^[A-Za-z0-9_-]+$/.test(path.slice(prefix.length))) throw new Error("导出地址不属于当前记录的本地反馈服务。");
  return path;
}
function safeFeedbackPracticeDownload(path, practiceId) {
  const prefix = "/api/feedback-practice/sessions/" + encodeURIComponent(practiceId) + "/exports/";
  if (typeof path !== "string" || !path.startsWith(prefix) || !/^[A-Za-z0-9_-]+$/.test(path.slice(prefix.length))) throw new Error("导出地址不属于当前独立演练会话。");
  return path;
}
function safeFeedbackCaseDownload(path, ledgerId, sessionId) {
  const prefix = "/api/acceptance/ledgers/" + encodeURIComponent(ledgerId) + "/case-sessions/" + encodeURIComponent(sessionId) + "/exports/";
  if (typeof path !== "string" || !path.startsWith(prefix) || !/^[A-Za-z0-9_-]+$/.test(path.slice(prefix.length))) throw new Error("导出地址不属于当前验收步骤会话。");
  return path;
}
function safeFeedbackOwnedDownload(path, id) {
  const prefix = "/api/owned-desktop-practice/sessions/" + encodeURIComponent(id) + "/feedback/exports/";
  if (typeof path !== "string" || !path.startsWith(prefix) || !/^[0-9a-f]{32}$/.test(path.slice(prefix.length))) throw new Error("导出地址不属于所选自有窗口练习。");
  return path;
}
function validatedFeedbackOwnedExport(result, preview, id) {
  const path = safeFeedbackOwnedDownload(result?.download_url, id);
  if (!/^[0-9a-f]{32}$/.test(preview.preview_id || "") || !ownedFeedbackHash(preview.preview_sha256) ||
      result.export_id !== preview.preview_id || result.preview_id !== preview.preview_id ||
      result.manifest_sha256 !== preview.preview_sha256 || !path.endsWith("/" + result.export_id) ||
      !ownedFeedbackHash(result.sha256) || !Number.isSafeInteger(result.bytes) || result.bytes < 1 ||
      result.scope !== "selected_saved_evidence_projection_not_complete_original" || result.external_upload !== false || result.ready_for_user_acceptance !== false) {
    throw new Error("导出结果与刚才确认的预览不一致，未触发下载。请重新核对本次记录。");
  }
  return path;
}
async function exportFeedback() {
  updateFeedbackControls(); if (el("feedback-export").disabled || !feedbackPreview) return;
  const request = feedbackRequestRevision, revision = feedbackPreviewRevision, scope = feedbackScopeKey(), preview = feedbackPreview;
  const mode = feedbackMode, identity = mode === "owned_desktop" ? feedbackOwnedId : mode === "practice" ? feedbackPracticeId : feedbackLedgerId;
  const caseLedger = feedbackCaseLedgerId, caseSession = feedbackCaseSessionId;
  feedbackBusy = true; updateFeedbackControls(); text("feedback-export-status", "正在生成本地反馈包…"); el("feedback-export-status").classList.remove("error");
  try {
    const response = await api(feedbackBase() + "/exports", feedbackCaseWriteBody({preview_id:preview.preview_id, expected_preview_sha256:preview.preview_sha256, confirmed:true}));
    if (!feedbackCurrent(request, scope) || revision !== feedbackPreviewRevision || preview !== feedbackPreview) return;
    const result = feedbackCaseResult(response, request, scope);
    const path = mode === "owned_desktop" ? validatedFeedbackOwnedExport(result, preview, identity) : mode === "case" ? safeFeedbackCaseDownload(result.download_url, caseLedger, caseSession) : mode === "practice" ? safeFeedbackPracticeDownload(result.download_url, identity) : safeFeedbackDownload(result.download_url, identity);
    const link = acceptanceNode("a", "下载已确认的反馈包", "acceptance-export-link");
    link.href = path; link.download = result.filename || "maple-feedback.zip";
    const message = "反馈包已在本机生成，包含刚才检查的实际文件和打包清单。没有上传或发送。";
    text("feedback-status", message); el("feedback-status").classList.remove("error");
    text("feedback-export-status", message);
    el("feedback-export-status").append(document.createElement("br"), link); link.click();
  } catch (error) { if (feedbackCurrent(request, scope) && revision === feedbackPreviewRevision) feedbackError(error, "feedback-export-status"); }
  finally { if (feedbackCurrent(request, scope)) { feedbackBusy = false; el("feedback-confirm").checked = false; updateFeedbackControls(); } }
}
bind("feedback-choose-ledger", "click", () => { location.hash = "acceptance"; });
bind("feedback-refresh", "click", loadFeedback);
bind("feedback-practice-show", "click", showFeedbackPracticeCatalog);
bind("feedback-practice-select", "change", renderFeedbackPracticeExample);
bind("feedback-practice-start", "click", startFeedbackPractice);
bind("feedback-practice-cancel", "click", closeFeedbackPracticeCatalog);
bind("feedback-practice-include-all", "click", useAllFeedbackPracticeContent);
bind("feedback-practice-leave", "click", () => { location.hash = "feedback"; });
bind("feedback-case-return", "click", returnFromFeedbackCase);
bind("feedback-owned-return", "click", () => { location.hash = "owned-desktop-practice"; });
bind("feedback-create-run-projection", "click", createSavedRunProjection);
bind("feedback-saved-run-select", "change", renderFeedbackSelectedRun);
bind("feedback-recording-select", "change", () => { renderFeedbackRecordingSession(true); updateFeedbackControls(); });
bind("feedback-recording-create", "click", createRecordingProjection);
bind("feedback-include", "change", () => { feedbackDraft().included = el("feedback-include").checked; renderFeedbackSources(); feedbackDraftEdited(); });
bind("feedback-literals", "input", () => { feedbackDraft().redact_literals = [...new Set(el("feedback-literals").value.split(/\r?\n/).filter(value => value.length))]; feedbackDraftEdited(); });
bind("feedback-mask-form", "submit", () => addFeedbackRectangle(Object.fromEntries(["x", "y", "width", "height"].map(key => [key, Number(el("feedback-mask-" + key).value)]))));
bind("feedback-mask-clear", "click", () => { feedbackDraft().rectangles = []; feedbackMaskPointer = null; feedbackDraftEdited(); drawFeedbackImage(); renderFeedbackMasks(); updateFeedbackControls(); });
bind("feedback-generate", "click", generateFeedbackPreview);
bind("feedback-confirm", "change", updateFeedbackControls);
bind("feedback-export", "click", exportFeedback);
el("feedback-image-canvas").addEventListener("pointerdown", event => {
  if (event.button !== 0 || feedbackBusy || feedbackNeedsRefresh || feedbackSourceLoading || !feedbackImage) return;
  invalidateFeedbackPreview(); updateFeedbackControls();
  feedbackMaskPointer = {...feedbackCanvasPoint(event), pointerId:event.pointerId};
  el("feedback-image-canvas").setPointerCapture(event.pointerId); event.preventDefault();
});
el("feedback-image-canvas").addEventListener("pointermove", event => {
  if (!feedbackMaskPointer || event.pointerId !== feedbackMaskPointer.pointerId) return;
  drawFeedbackImage(feedbackPointerRectangle(feedbackCanvasPoint(event))); event.preventDefault();
});
el("feedback-image-canvas").addEventListener("pointerup", event => {
  if (!feedbackMaskPointer || event.pointerId !== feedbackMaskPointer.pointerId) return;
  const rectangle = feedbackPointerRectangle(feedbackCanvasPoint(event)); feedbackMaskPointer = null;
  if (rectangle.width > 0 && rectangle.height > 0) addFeedbackRectangle(rectangle); else drawFeedbackImage();
  event.preventDefault();
});
el("feedback-image-canvas").addEventListener("pointercancel", () => { feedbackMaskPointer = null; drawFeedbackImage(); });

function setupForm() {
  const kind = el("run-kind").value, run = kind === "run";
  show("run-config-fields",run); show("run-source-fields",!run);
  const inputKind = kind === "verify_bundle" ? "export_bundle" : "run";
  const available = jobs.filter(j=>j.state==="finished" && j.kind===inputKind);
  options("source-select", available.map(j=>[j.id,label(j.kind)+" · "+j.id.slice(0,8)]));
  el("submit-run").disabled = !catalog || (!run && !available.length);
  text("submit-run", run ? "预览任务" : "启动验证");
  window.MapleTaskStartPreview?.syncForm();
}
function drawJobs() {
  text("run-count",jobs.length); show("runs-empty",!jobs.length); show("run-table",!!jobs.length);
  const list=el("run-list"); list.replaceChildren();
  for (const job of jobs) {
    const row=document.createElement("tr");
    for (const value of [label(job.kind), label(job.outcome||job.state),
                         new Date(job.created).toLocaleString("zh-CN")]) {
      const cell=document.createElement("td"); cell.textContent=value; row.append(cell);
    }
    const cell=document.createElement("td"), button=document.createElement("button");
    button.className="button subtle"; button.textContent="查看 "+job.id.slice(0,6);
    button.addEventListener("click",()=>chooseJob(job.id).catch(fail));
    cell.append(button); row.append(cell); list.append(row);
  }
  setupForm();
}
async function refresh() {
  if (refreshing) return;
  refreshing=true;
  try {
    if (!catalog) { catalog=await api("content"); displayContent(); }
    jobs=await api("jobs"); drawJobs();
    text("connection-label","本机已连接"); text("server-version","Maple Vision · 离线工作台");
    el("connection-dot").className="status-dot";
    if (selected && (!detail || ["queued","running"].includes(detail.state))) await loadJob();
  } catch(error) {
    text("connection-label","连接失败"); el("connection-dot").className="status-dot bad"; throw error;
  } finally { refreshing=false; }
}
async function chooseJob(id) {
  selected=id; detail=null; selectionRevision++; traceOffset=0; evidence="summary"; stopPlay();
  window.MapleOfflineRunStop?.reset();
  window.MapleSavedRunEvents?.reset();
  el("frame-range").value=0; await loadJob();
}
async function loadJob(shouldApply = () => true) {
  const id=selected, version=selectionRevision;
  const data=await api("jobs/"+id);
  if (id!==selected || version!==selectionRevision || !shouldApply()) return;
  detail=data; show("run-detail",true); text("detail-status",label(data.outcome || data.state));
  text("detail-heading",label(data.kind)+" · "+id.slice(0,8)); show("cancel-job",data.state==="queued");
  const result=data.result || {}, box=el("result-metrics"); box.replaceChildren();
  for (const [name,val] of [["结果",label(data.outcome||data.state)],["动作数",result.steps??"—"],["可看帧数",data.frames.length]]) {
    const item=document.createElement("div"); item.className="metric";
    const dt=document.createElement("dt"),dd=document.createElement("dd"); dt.textContent=name; dd.textContent=val;
    item.append(dt,dd); box.append(item);
  }
  el("frame-range").max=Math.max(0,data.frames.length-1);
  drawFrame(); await drawEvidence();
  if (id===selected && version===selectionRevision) await window.MapleOfflineRunStop?.inspect(data);
}
function stopPlay(){ clearInterval(playTimer); playTimer=null; text("frame-play","▷"); }
function drawFrame() {
  const range=el("frame-range"), frame=detail?.frames[Number(range.value)];
  show("replay-frame",!!frame); show("frame-empty",!frame);
  for (const id of ["frame-prev","frame-play","frame-range","frame-next"]) el(id).disabled=!frame;
  text("frame-caption",frame==="final"?"终帧":(frame?"第 "+Number(frame)+" 帧":""));
  if (frame) el("replay-frame").src="/api/jobs/"+selected+"/frames/"+frame;
}
function moveFrame(step) {
  const range=el("frame-range"); range.value=Math.max(0,Math.min(+range.max,+range.value+step)); drawFrame();
}
async function drawEvidence() {
  const id=selected, tab=evidence, offset=traceOffset;
  document.querySelectorAll("[data-evidence]").forEach(b=>{
    const active=b.dataset.evidence===tab; b.classList.toggle("active",active); b.setAttribute("aria-selected",active);
  });
  show("trace-controls",tab==="trace");
  const events = tab === "events";
  show("saved-run-events",events); show("evidence-json",!events);
  el("run-evidence-grid").classList.toggle("events-active",events);
  if (!events) window.MapleSavedRunEvents?.leave();
  if (!detail) return;
  if (events) { stopPlay(); await window.MapleSavedRunEvents?.inspect(detail); return; }
  if (tab==="trace") {
    const rows=await api("jobs/"+id+"/trace?offset="+offset);
    if (id!==selected || evidence!==tab || traceOffset!==offset) return;
    text("evidence-json",pretty(rows)); text("trace-page",rows.length?(offset+1)+"–"+(offset+rows.length):"没有更多记录");
    el("trace-prev").disabled=!offset; el("trace-next").disabled=rows.length<4;
  } else {
    text("evidence-json",pretty(tab==="config"?detail.config:(detail.result || {state:detail.state,error:detail.error})));
  }
}

function stopRecordingPlay() {
  clearTimeout(recordingPlayTimer); recordingPlayTimer=null; text("recording-play","▷");
  updateRecordingTargetControls();
}
function recordingLabel(session) {
  const start=session.source_start_frame || 0;
  return "单窗口 · " + session.source_name + " · 源帧 " + start + "–" + session.source_end_frame;
}
function coverageLabel(coverage) {
  return "连续覆盖 · " + coverage.source_name + " · 源帧 " + coverage.decoded_source_range.join("–");
}
const recordingEventNames={
  rope_contact_visible:"接绳可见",
  layer_change_visible:"层位变化可见",
  level_change_visible:"层位变化可见",
  attack_motion_visible:"攻击动作可见",
  damage_feedback_visible:"伤害反馈可见"
};
function recordingEvents() {
  if (!recordingDetail) return [];
  if (recordingDetail.viewer_kind==="coverage") {
    return recordingDetail.reviewed_visible_events.map(event=>({
      ...event,
      start_index:recordingDetail.frames.findIndex(frame=>frame.source_sequence===event.start_source_sequence),
      end_index:recordingDetail.frames.findIndex(frame=>frame.source_sequence===event.end_source_sequence),
      display_range:"源帧 "+event.start_source_sequence+"–"+event.end_source_sequence
    }));
  }
  const events=[];
  for (const item of recordingDetail.reviewed_event_reports) for (const event of item.report.events) {
    events.push({
      ...event,
      reviewer:item.report.reviewer,
      verified:item.verification.verified,
      start_index:event.start.sequence,
      end_index:event.end.sequence,
      display_range:"窗口帧 "+event.start.sequence+"–"+event.end.sequence
    });
  }
  return events.sort((a,b)=>a.start_index-b.start_index || a.end_index-b.end_index || a.kind.localeCompare(b.kind));
}
function updateRecordingEventNavigation(current) {
  const events=recordingEvents().filter(event=>event.start_index>=0 && event.end_index>=event.start_index);
  const active=events.filter(event=>event.start_index<=current && current<=event.end_index);
  const previous=[...events].reverse().find(event=>event.start_index<current);
  const next=events.find(event=>event.start_index>current);
  el("recording-event-prev").disabled=!previous;
  el("recording-event-next").disabled=!next;
  if (active.length) {
    text("recording-event-status","当前："+active.map(event=>(recordingEventNames[event.kind] || event.kind)+"（"+event.display_range+"）").join("；"));
  } else {
    text("recording-event-status","当前帧无已复核事件 · 共 "+events.length+" 条");
  }
}
function updateRecordingTargetControls() {
  const ready=!!recordingDisplayedFrame && !recordingPlayTimer;
  const draft=recordingTargetDraft && recordingTargetDraft.frame===recordingDisplayedFrame;
  el("recording-target-start").disabled=!ready;
  el("recording-target-zoom").disabled=!ready || !!recordingTargetPointer;
  el("recording-target-clear").disabled=!draft && !recordingTargetSelecting && !recordingTargetRequest;
  el("recording-target-confirm").disabled=!draft || !!recordingTargetRequest;
  el("recording-target-export").disabled=!ready || !draft || !!recordingTargetRequest ||
    !el("recording-target-confirm").checked || !el("recording-target-reviewer").value.trim() ||
    !el("recording-target-subject").value.trim();
}
function clearRecordingTarget(message="尚未选定目标。") {
  recordingTargetRevision++;
  const pointer=recordingTargetPointer;
  recordingTargetDraft=null; recordingTargetPointer=null; recordingTargetSelecting=false;
  recordingTargetRequest=null;
  if (pointer && pointer.image.hasPointerCapture(pointer.id)) pointer.image.releasePointerCapture(pointer.id);
  el("recording-target-confirm").checked=false;
  el("recording-frame-viewport").classList.remove("target-selecting");
  show("recording-target-box",false); show("recording-target-preview",false);
  text("recording-target-coordinates","尚未选定目标。");
  text("recording-target-status",message);
  updateRecordingTargetControls();
}
function resetRecordingFrame(message="正在加载画面…") {
  recordingFrameRevision++;
  recordingDisplayedFrame=null;
  clearRecordingTarget(message);
  const viewport=el("recording-frame-viewport");
  viewport.classList.remove("zoomed"); viewport.scrollLeft=0; viewport.scrollTop=0;
  text("recording-target-zoom","放大 2×"); el("recording-target-zoom").setAttribute("aria-pressed","false");
  show("recording-frame",false); show("recording-frame-empty",true);
  text("recording-frame-empty",message);
  return recordingFrameRevision;
}
function recordingImageGeometry(image) {
  const rect=image.getBoundingClientRect();
  if (!image.naturalWidth || !image.naturalHeight || !rect.width || !rect.height) return null;
  const scale=Math.min(rect.width/image.naturalWidth,rect.height/image.naturalHeight);
  return {scale,left:rect.left+(rect.width-image.naturalWidth*scale)/2,
    top:rect.top+(rect.height-image.naturalHeight*scale)/2,
    width:image.naturalWidth,height:image.naturalHeight};
}
function recordingImagePoint(event,clamp=false) {
  const image=el("recording-frame"), geometry=recordingImageGeometry(image);
  if (!geometry || recordingDisplayedFrame?.image!==image) return null;
  const x=(event.clientX-geometry.left)/geometry.scale, y=(event.clientY-geometry.top)/geometry.scale;
  if (!clamp && (x<0 || y<0 || x>geometry.width || y>geometry.height)) return null;
  return {x:Math.max(0,Math.min(geometry.width,x)),y:Math.max(0,Math.min(geometry.height,y))};
}
function renderRecordingTargetBox() {
  const image=el("recording-frame"), geometry=recordingImageGeometry(image);
  const pointer=recordingTargetPointer;
  const bbox=pointer
    ? [Math.min(pointer.start.x,pointer.current.x),Math.min(pointer.start.y,pointer.current.y),
      Math.max(pointer.start.x,pointer.current.x),Math.max(pointer.start.y,pointer.current.y)]
    : recordingTargetDraft?.bbox;
  if (!bbox || !geometry || recordingDisplayedFrame?.image!==image) return show("recording-target-box",false);
  const stage=el("recording-frame-stage").getBoundingClientRect(), box=el("recording-target-box");
  box.style.left=(geometry.left-stage.left+bbox[0]*geometry.scale)+"px";
  box.style.top=(geometry.top-stage.top+bbox[1]*geometry.scale)+"px";
  box.style.width=((bbox[2]-bbox[0])*geometry.scale)+"px";
  box.style.height=((bbox[3]-bbox[1])*geometry.scale)+"px";
  show("recording-target-box",true);
}
function previewRecordingTarget() {
  const draft=recordingTargetDraft, image=el("recording-frame");
  if (!draft || draft.frame!==recordingDisplayedFrame || draft.frame.image!==image) return;
  const [x1,y1,x2,y2]=draft.bbox, width=x2-x1, height=y2-y1;
  const canvas=el("recording-target-preview"), scale=Math.min(4,320/width,200/height);
  canvas.width=Math.max(1,Math.round(width*scale)); canvas.height=Math.max(1,Math.round(height*scale));
  const context=canvas.getContext("2d"); context.imageSmoothingEnabled=false;
  context.drawImage(image,x1,y1,width,height,0,0,canvas.width,canvas.height);
  show("recording-target-preview",true);
  text("recording-target-coordinates","源帧 "+draft.frame.source_sequence+" · 原图 "+image.naturalWidth+"×"+
    image.naturalHeight+" · 人物框 ["+draft.bbox.join(", ")+"]");
  renderRecordingTargetBox();
}
function recordingTargetDown(event) {
  if (!recordingTargetSelecting || !recordingDisplayedFrame || recordingTargetPointer ||
      event.button!==0 || !event.isPrimary) return;
  const point=recordingImagePoint(event);
  if (!point) { text("recording-target-status","请在原图内框选，画面留白不属于源像素。"); return; }
  event.preventDefault();
  recordingTargetRevision++; recordingTargetRequest=null; recordingTargetDraft=null;
  el("recording-target-confirm").checked=false; show("recording-target-preview",false);
  recordingTargetPointer={id:event.pointerId,image:event.currentTarget,start:point,current:point};
  event.currentTarget.setPointerCapture(event.pointerId);
  renderRecordingTargetBox(); updateRecordingTargetControls();
}
function recordingTargetMove(event) {
  if (!recordingTargetPointer || recordingTargetPointer.id!==event.pointerId) return;
  const point=recordingImagePoint(event,true);
  if (!point) return;
  event.preventDefault(); recordingTargetPointer.current=point; renderRecordingTargetBox();
}
function recordingTargetUp(event) {
  const pointer=recordingTargetPointer;
  if (!pointer || pointer.id!==event.pointerId) return;
  event.preventDefault();
  const point=recordingImagePoint(event,true);
  recordingTargetPointer=null;
  if (pointer.image.hasPointerCapture(pointer.id)) pointer.image.releasePointerCapture(pointer.id);
  if (!point || Math.abs(point.x-pointer.start.x)<1 || Math.abs(point.y-pointer.start.y)<1) {
    show("recording-target-box",false);
    text("recording-target-status","人物框至少需要 1×1 个源像素，请重新拖框。");
    updateRecordingTargetControls(); return;
  }
  const bbox=[Math.floor(Math.min(pointer.start.x,point.x)),Math.floor(Math.min(pointer.start.y,point.y)),
    Math.ceil(Math.max(pointer.start.x,point.x)),Math.ceil(Math.max(pointer.start.y,point.y))];
  recordingTargetDraft={frame:recordingDisplayedFrame,bbox}; recordingTargetSelecting=false;
  el("recording-frame-viewport").classList.remove("target-selecting");
  previewRecordingTarget();
  text("recording-target-status","核对人物预览和目标说明后，勾选确认并导出。");
  updateRecordingTargetControls();
}
function recordingTargetCancel(event) {
  if (recordingTargetPointer?.id===event.pointerId) clearRecordingTarget("框选已取消，可重新选定目标。");
}
function loadRecordingImage(url,frame,version) {
  const image=new Image();
  image.alt="已校验录像的原始导入帧"; image.draggable=false;
  image.onload=()=>{
    if (version!==recordingFrameRevision || selectedRecording!==frame.viewer) return;
    if (!image.naturalWidth || !image.naturalHeight || !/^[0-9a-f]{64}$/.test(frame.rgb_sha256)) {
      text("recording-target-status","画面或源帧身份不完整，无法选定目标。"); return;
    }
    image.onload=null; image.id="recording-frame";
    for (const [name,handler] of [["pointerdown",recordingTargetDown],["pointermove",recordingTargetMove],
      ["pointerup",recordingTargetUp],["pointercancel",recordingTargetCancel],["lostpointercapture",recordingTargetCancel]]) {
      image.addEventListener(name,handler);
    }
    el("recording-frame").replaceWith(image);
    recordingDisplayedFrame={...frame,image};
    show("recording-frame-empty",false);
    text("recording-target-status","源帧 "+frame.source_sequence+" 已加载，可框选观察目标。");
    updateRecordingTargetControls();
  };
  image.onerror=()=>{
    if (version!==recordingFrameRevision || selectedRecording!==frame.viewer) return;
    text("recording-frame-empty","画面加载失败，请重新选择帧。");
    text("recording-target-status","当前画面不可用，不能选定目标。");
  };
  image.src=url;
}
function recordingTargetEdited() {
  recordingTargetRevision++; recordingTargetRequest=null;
  el("recording-target-confirm").checked=false;
  if (recordingTargetDraft) text("recording-target-status","目标设置已变更，请重新核对并确认。");
  updateRecordingTargetControls();
}
async function exportRecordingTarget() {
  updateRecordingTargetControls();
  if (el("recording-target-export").disabled) return;
  const draft=recordingTargetDraft, frame=recordingDisplayedFrame, revision=recordingTargetRevision;
  const fresh=el("recording-target-fresh").checked;
  const body={source_sequence:frame.source_sequence,rgb_sha256:frame.rgb_sha256,bbox:[...draft.bbox],
    reviewer:el("recording-target-reviewer").value.trim(),subject:el("recording-target-subject").value.trim(),user_confirmed:true};
  if (fresh) body.initialization={mode:"fresh_current_observation",algorithm_version:"manual-anchor-fresh-state-v1"};
  const request={revision,draft,frame}; recordingTargetRequest=request;
  const current=()=>recordingTargetRequest===request && revision===recordingTargetRevision &&
    draft===recordingTargetDraft && frame===recordingDisplayedFrame && frame.viewer===selectedRecording &&
    el("recording-target-confirm").checked && el("recording-target-reviewer").value.trim()===body.reviewer &&
    el("recording-target-subject").value.trim()===body.subject && el("recording-target-fresh").checked===fresh;
  text("recording-target-status","正在核对源像素并生成目标选择…"); updateRecordingTargetControls();
  try {
    const document=await api("recordings/"+frame.session_id+"/actor-selection",body);
    if (!current()) return;
    const initialization=document.initialization;
    const modeMatches=fresh
      ? document.schema_version===2 && initialization && !Array.isArray(initialization) &&
        Object.keys(initialization).length===2 && initialization.mode===body.initialization.mode &&
        initialization.algorithm_version===body.initialization.algorithm_version
      : document.schema_version===1 && !Object.prototype.hasOwnProperty.call(document,"initialization");
    if (!modeMatches || document.kind!=="recording_actor_selection" ||
        document.source?.session_id!==frame.session_id || document.anchor?.source_sequence!==body.source_sequence ||
        document.anchor.rgb_sha256!==body.rgb_sha256 || JSON.stringify(document.anchor.bbox)!==JSON.stringify(body.bbox) ||
        document.anchor.reviewer!==body.reviewer || document.anchor.subject!==body.subject) {
      throw new Error("返回的目标选择与当前画面不符，请重新核对。");
    }
    downloadJson(document,"actor-selection.json");
    text("recording-target-status","目标选择已导出，可用于录像跟踪。本页尚未运行跟踪。");
  } catch (error) {
    if (!current()) return;
    el("recording-target-confirm").checked=false;
    text("recording-target-status","导出失败："+(error.message || String(error)));
  } finally {
    if (recordingTargetRequest===request) { recordingTargetRequest=null; updateRecordingTargetControls(); }
  }
}
async function loadRecordings() {
  const version=++recordingRevision;
  resetRecordingFrame("正在加载录像列表…");
  [recordingSessions,recordingCoverages]=await Promise.all([api("recordings"),api("recording-coverages")]);
  if (version!==recordingRevision) return;
  recordingsLoaded=true;
  const choices=[
    ...recordingCoverages.map(coverage=>["coverage:"+coverage.coverage_sha256,coverageLabel(coverage)]),
    ...recordingSessions.map(session=>["session:"+session.session_id,recordingLabel(session)])
  ];
  text("recording-count",choices.length);
  show("recordings-empty",!choices.length);
  show("recordings-workspace",!!choices.length);
  if (!choices.length) { selectedRecording=""; recordingDetail=null; return; }
  options("recording-select",choices);
  if (!choices.some(([identity])=>identity===selectedRecording)) {
    selectedRecording=choices[0][0];
    el("recording-select").value=selectedRecording;
  }
  await loadRecording();
}
async function loadRecording() {
  const identity=selectedRecording, version=++recordingRevision;
  stopRecordingPlay(); recordingDetail=null;
  resetRecordingFrame("正在加载录像窗口…");
  const coverage=identity.startsWith("coverage:"), key=identity.slice(identity.indexOf(":")+1);
  const data=await api((coverage?"recording-coverages/":"recordings/")+key);
  if (identity!==selectedRecording || version!==recordingRevision) return;
  recordingDetail={...data,viewer_kind:coverage?"coverage":"session",viewer_key:key};
  const start=coverage?data.decoded_source_range[0]:(data.source_start_frame || 0);
  const end=coverage?data.decoded_source_range[1]:data.source_end_frame;
  text("recording-source",data.source_name+" · SHA-256 "+data.source_sha256.slice(0,16)+"… · "+data.permission+" / "+data.license);
  const events=coverage?data.reviewed_events:data.reviewed_event_reports.reduce((total,item)=>total+item.report.events.length,0);
  const metrics=el("recording-metrics"); metrics.replaceChildren();
  for (const [name,value] of [["帧数",coverage?data.decoded_frame_count:data.frame_count],["可见事件",events],["源帧范围",start+"–"+end]]) {
    const item=document.createElement("div"); item.className="metric";
    const dt=document.createElement("dt"), dd=document.createElement("dd"); dt.textContent=name; dd.textContent=value;
    item.append(dt,dd); metrics.append(item);
  }
  const range=el("recording-range"); range.max=Math.max(0,data.frames.length-1); range.value=0;
  const seek=el("recording-source-frame");
  seek.min=start; seek.max=end; seek.value=start;
  drawRecordingFrame();
}
function drawRecordingFrame() {
  const range=el("recording-range"), frame=recordingDetail?.frames[Number(range.value)];
  const version=resetRecordingFrame(frame?"正在加载画面…":"选择录像窗口以查看画面");
  for (const id of ["recording-prev","recording-play","recording-range","recording-next"]) el(id).disabled=!frame;
  if (!frame) {
    el("recording-event-prev").disabled=true; el("recording-event-next").disabled=true;
    text("recording-frame-caption",""); text("recording-event-status","当前帧无已复核事件。"); text("recording-evidence",""); return;
  }
  updateRecordingEventNavigation(Number(range.value));
  const coverage=recordingDetail.viewer_kind==="coverage";
  const source=coverage?frame.source_sequence:(recordingDetail.source_start_frame || 0)+frame.sequence;
  text("recording-frame-caption","源帧 "+source+" · 窗口帧 "+frame.sequence+" · "+frame.timestamp_ms+" ms");
  const url=coverage
    ? "/api/recording-coverages/"+recordingDetail.viewer_key+"/frames/"+source
    : "/api/recordings/"+recordingDetail.viewer_key+"/frames/"+frame.sequence;
  loadRecordingImage(url,{viewer:selectedRecording,source_sequence:source,rgb_sha256:frame.rgb_sha256,
    session_id:coverage?frame.session_id:recordingDetail.session_id},version);
  if (coverage) {
    const visibleNow=recordingDetail.reviewed_visible_events
      .filter(event=>event.start_source_sequence<=source && source<=event.end_source_sequence)
      .map(event=>event.kind);
    text("recording-evidence",pretty({
      coverage:{coverage_sha256:recordingDetail.coverage_sha256,verified:recordingDetail.verified,contiguous:recordingDetail.contiguous,decoder_stop_reached:recordingDetail.decoder_stop_reached,windows:recordingDetail.windows},
      current_frame:{...frame,visible_events:visibleNow},
      reviewed_visible_events:recordingDetail.reviewed_visible_events,
      limitations:recordingDetail.limitations
    }));
  } else {
    const reports=recordingDetail.reviewed_event_reports.map(item=>({
      verified:item.verification.verified,
      scope:item.verification.scope,
      reviewer:item.report.reviewer,
      visible_events:item.report.events,
      limitations:item.report.limitations
    }));
    const visibleNow=[];
    for (const report of reports) for (const event of report.visible_events) {
      if (event.start.sequence<=frame.sequence && frame.sequence<=event.end.sequence) visibleNow.push(event.kind);
    }
    text("recording-evidence",pretty({
      session:{session_id:recordingDetail.session_id,validated:recordingDetail.validated,timing_accuracy:recordingDetail.timing_accuracy,timebase:recordingDetail.timebase,truncated:recordingDetail.truncated,completion_reason:recordingDetail.completion_reason},
      current_frame:{...frame,source_sequence:source,visible_events:visibleNow},
      reviewed_event_reports:reports,
      limitations:recordingDetail.limitations
    }));
  }
}
function moveRecordingFrame(step) {
  const range=el("recording-range"); range.value=Math.max(0,Math.min(+range.max,+range.value+step)); drawRecordingFrame();
}
function moveRecordingEvent(direction) {
  const range=el("recording-range"), current=Number(range.value);
  const events=recordingEvents().filter(event=>event.start_index>=0 && event.end_index>=event.start_index);
  const target=direction<0
    ? [...events].reverse().find(event=>event.start_index<current)
    : events.find(event=>event.start_index>current);
  if (!target) return;
  stopRecordingPlay(); range.value=target.start_index; drawRecordingFrame();
}
function playRecordingFrame() {
  const range=el("recording-range");
  if (+range.value>=+range.max) return stopRecordingPlay();
  const current=recordingDetail.frames[+range.value], next=recordingDetail.frames[+range.value+1];
  moveRecordingFrame(1);
  recordingPlayTimer=setTimeout(playRecordingFrame,Math.max(20,Math.min(500,next.timestamp_ms-current.timestamp_ms)));
}
function drawSim(data) {
  show("sim-key-log", false);
  sim=data; sessionStorage.setItem("maple-session",data.id);
  show("sim-controls",true); show("sim-frame",true); show("sim-empty",false);
  el("sim-frame").src="data:image/png;base64,"+data.image;
  text("sim-clock",data.timestamp_ms+" ms · 第 "+data.sequence+" 帧");
  text("sim-json",pretty(data[simEvidence]));
  show("sim-outcome",!!data.receipt);
  if (data.receipt) text("sim-outcome",(data.receipt.accepted?"已接受":"未接受")+" · "+data.receipt.reason);
}
async function simOperation(operation) {
  if (simBusy || !sim) return;
  simBusy=true;
  const controls=["sim-step","sim-save","sim-restore","sim-reset","sim-create"].map(el);
  controls.forEach(button=>{button.disabled=true;});
  try {
    const request={operation,revision:sim.revision};
    if(operation==="step") {
      const kind=el("sim-action").value;
      request.action={kind,
        direction:["move","climb","jump","jump_attack","attack","cast"].includes(kind)?+el("sim-direction").value:0,
        skill:kind==="cast" ? el("sim-skill").value : "basic",
        target:["interact","portal"].includes(kind)?el("sim-target").value:""};
    }
    drawSim(await api("sessions/"+sim.id,request));
    if (operation !== "step") {
      text("sim-outcome", {save:"已保存当前状态",restore:"已恢复存档",reset:"已重置到初始状态"}[operation]);
      show("sim-outcome",true);
    }
  } catch(error) { drawSim(await api("sessions/"+sim.id)); throw error; }
  finally { simBusy=false; controls.forEach(button=>{button.disabled=false;}); }
}
document.querySelectorAll("[data-view]").forEach(b=>b.onclick=()=>{location.hash=b.dataset.view;});
window.addEventListener("hashchange",()=>chooseView(location.hash.slice(1)));
document.querySelectorAll("[data-evidence]").forEach(b=>b.onclick=()=>{evidence=b.dataset.evidence;drawEvidence().catch(fail);});
document.querySelectorAll("[data-sim-evidence]").forEach(b=>b.onclick=()=>{
  simEvidence=b.dataset.simEvidence;
  document.querySelectorAll("[data-sim-evidence]").forEach(node=>{
    const active=node===b; node.classList.toggle("active",active); node.setAttribute("aria-selected",active);
  });
  if (sim) text("sim-json",pretty(sim[simEvidence]));
});
bind("refresh","click",refresh); bind("run-kind","change",setupForm);
bind("run-form","submit",async()=>{
  const kind=el("run-kind").value, body={kind};
  if(kind==="run") {
    if (!window.MapleTaskStartPreview) throw new Error("任务预览页面尚未加载，请刷新页面。");
    await window.MapleTaskStartPreview.preview();
    return;
  }
  else body.source=el("source-select").value;
  el("submit-run").disabled=true;
  try { const created=await api("jobs",body); await chooseJob(created.id); await refresh(); }
  finally { setupForm(); }
});
bind("cancel-job","click",async()=>{ await api("jobs/"+selected+"/cancel",{}); await loadJob(); await refresh(); });
bind("frame-range","input",drawFrame); bind("frame-prev","click",()=>moveFrame(-1)); bind("frame-next","click",()=>moveFrame(1));
bind("frame-play","click",()=>{
  if(playTimer) return stopPlay();
  const range=el("frame-range"); if (+range.value===+range.max) range.value=0;
  drawFrame(); text("frame-play","Ⅱ");
  playTimer=setInterval(()=>{ if(+range.value>=+range.max) stopPlay(); else moveFrame(1); },200);
});
bind("recording-select","change",async()=>{selectedRecording=el("recording-select").value; await loadRecording();});
bind("recording-range","input",()=>{stopRecordingPlay(); drawRecordingFrame();});
bind("recording-seek","submit",()=>{
  if (!recordingDetail) return;
  const source=el("recording-source-frame").valueAsNumber;
  const start=recordingDetail.viewer_kind==="coverage"
    ? recordingDetail.decoded_source_range[0]
    : (recordingDetail.source_start_frame || 0);
  const index=source-start;
  if (!Number.isSafeInteger(index) || !recordingDetail.frames[index]) return;
  stopRecordingPlay(); el("recording-range").value=index; drawRecordingFrame();
});
bind("recording-prev","click",()=>{stopRecordingPlay(); moveRecordingFrame(-1);});
bind("recording-next","click",()=>{stopRecordingPlay(); moveRecordingFrame(1);});
bind("recording-event-prev","click",()=>moveRecordingEvent(-1));
bind("recording-event-next","click",()=>moveRecordingEvent(1));
bind("recording-play","click",()=>{
  if(recordingPlayTimer) return stopRecordingPlay();
  const range=el("recording-range"); if(+range.value===+range.max) range.value=0;
  drawRecordingFrame(); text("recording-play","Ⅱ"); playRecordingFrame();
});
bind("recording-target-start","click",()=>{
  if (!recordingDisplayedFrame) return;
  stopRecordingPlay(); clearRecordingTarget("请在原图中拖框包住目标人物，可从任意方向开始。");
  recordingTargetSelecting=true;
  el("recording-frame-viewport").classList.add("target-selecting");
  updateRecordingTargetControls();
});
bind("recording-target-clear","click",()=>clearRecordingTarget("选择已清空，可重新框选人物。"));
bind("recording-target-zoom","click",()=>{
  if (!recordingDisplayedFrame || recordingTargetPointer) return;
  const viewport=el("recording-frame-viewport"), zoomed=viewport.classList.toggle("zoomed");
  text("recording-target-zoom",zoomed?"还原大小":"放大 2×");
  el("recording-target-zoom").setAttribute("aria-pressed",String(zoomed));
  if (!zoomed) { viewport.scrollLeft=0; viewport.scrollTop=0; }
  requestAnimationFrame(renderRecordingTargetBox);
});
bind("recording-target-reviewer","input",recordingTargetEdited);
bind("recording-target-subject","input",recordingTargetEdited);
bind("recording-target-fresh","change",recordingTargetEdited);
bind("recording-target-confirm","change",()=>{
  recordingTargetRevision++; recordingTargetRequest=null;
  if (recordingTargetDraft) text("recording-target-status",el("recording-target-confirm").checked
    ? "已确认当前人物框、说明和观察模式，可导出目标选择。":"请核对人物框、目标说明和观察模式后确认。");
  updateRecordingTargetControls();
});
bind("recording-target-form","submit",exportRecordingTarget);
new ResizeObserver(renderRecordingTargetBox).observe(el("recording-frame-stage"));
bind("trace-next","click",async()=>{traceOffset+=4; await drawEvidence();});
bind("trace-prev","click",async()=>{traceOffset=Math.max(0,traceOffset-4); await drawEvidence();});
bind("sim-form","submit",async()=>drawSim(await api("sessions",{job:el("sim-class").value,map_id:el("sim-map").value,seed:+el("sim-seed").value})));
for(const op of ["step","save","reset","restore"]) bind("sim-"+op,"click",()=>simOperation(op));
chooseView(location.hash.slice(1)); refresh().catch(fail);
const saved=sessionStorage.getItem("maple-session");
if(saved) api("sessions/"+saved).then(drawSim).catch(()=>sessionStorage.removeItem("maple-session"));
setInterval(()=>{ if (activeView==="runs" && !document.hidden) refresh().catch(fail); },2000);

function keyProfileId() {
  return "maple.keybindings.v1." + el("keys-character").value.trim();
}
function keyConfirmationId(profile) {
  return "maple.keyconfirmation.v1." + profile;
}
function storedKeyProfile(profile) {
  const saved = localStorage.getItem("maple.keybindings.v1." + profile);
  if (saved === null) throw new Error("请先在角色键位页确认该角色。");
  const bindings = [];
  for (const line of saved.split("\n").filter(Boolean)) {
    const split = line.indexOf("=");
    if (split < 1) throw new Error("保存的角色键位格式无效，请重新确认。");
    bindings.push({skill:line.slice(0,split).trim(),key:line.slice(split+1).trim()});
  }
  if (!bindings.length) throw new Error("该角色没有已确认的键位。");
  return {schema_version:1,profile_id:profile,bindings};
}
function downloadJson(value, name) {
  const url = URL.createObjectURL(new Blob([pretty(value) + "\n"], {type:"application/json"}));
  const link = document.createElement("a");
  link.href = url; link.download = name; link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
bind("keys-export", "click", async () => {
  const profile = storedKeyProfile(el("keys-character").value.trim());
  const validated = await api("input-profile", profile);
  downloadJson(validated, "input-bindings.json");
});
bind("keys-export-confirmation", "click", () => {
  const profile = el("keys-character").value.trim();
  const source = localStorage.getItem(keyConfirmationId(profile));
  if (source === null) { text("keys-status", "请先核对并保存此角色的键位确认凭证。"); return; }
  try { downloadJson(JSON.parse(source), "input-binding-confirmation.json"); }
  catch { text("keys-status", "保存的确认凭证无效，请重新核对并保存。"); }
});
let keyEditRevision = 0, keyImageRevision = 0, keyImageEvidence = null, keyImageBusy = false;
let rowAnchors = null, rowReviewDraft = null, keyGridReview = null;
bind("keys-row-start", "click", () => {
  keyEditRevision++;
  rowAnchors = []; rowReviewDraft = null; keyGridReview = null;
  el("keys-row-crops").replaceChildren();
  show("keys-row-confirm", false);
  text("keys-row-status", "依次点击截图中的 A、L 键中心。");
});
function orderedRowKeys(keys) {
  return [..."ASDFGHJKL"].filter(key => keys.has(key));
}
function updateRowDraftStatus() {
  const keys = orderedRowKeys(rowReviewDraft.confirmed);
  text("keys-row-status", "当前选择 " + (keys.join("、") || "0 项") +
    "。点九格可纠正，再确认复核结果。");
}
bind("keys-row-confirm", "click", () => {
  if (!rowReviewDraft) return;
  keyEditRevision++;
  keyGridReview = {
    schema_version:1,
    row:"ASDFGHJKL",
    anchors:rowReviewDraft.anchors,
    algorithm_candidate_keys:rowReviewDraft.algorithm,
    confirmed_content_keys:orderedRowKeys(rowReviewDraft.confirmed),
    user_reviewed:true
  };
  show("keys-row-confirm", false);
  text("keys-row-status", "九格复核已确认，将写入本次键位确认凭证。");
});
el("keys-image").addEventListener("click", event => {
  if (!rowAnchors || !keyImageEvidence) return;
  const image = event.currentTarget, rect = image.getBoundingClientRect();
  rowAnchors.push({
    x:(event.clientX - rect.left) * image.naturalWidth / rect.width,
    y:(event.clientY - rect.top) * image.naturalHeight / rect.height
  });
  if (rowAnchors.length === 1) { text("keys-row-status", "现在点击 L 键中心。"); return; }
  const [a, l] = rowAnchors;
  rowAnchors = null;
  const pitch = (l.x - a.x) / 8, size = Math.round(pitch * 0.9);
  if (pitch < 8 || pitch > 160 || Math.abs(l.y - a.y) > pitch / 3 ||
      a.x - size / 2 < 0 || l.x + size / 2 > image.naturalWidth ||
      Math.min(a.y,l.y) - size / 2 < 0 || Math.max(a.y,l.y) + size / 2 > image.naturalHeight) {
    text("keys-row-status", "定位超出范围，请重新选择同一行的 A、L 中心。"); return;
  }
  const keys = "ASDFGHJKL", marked = [];
  for (let i = 0; i < keys.length; i++) {
    const tile = document.createElement("canvas");
    tile.width = tile.height = size;
    const ctx = tile.getContext("2d");
    ctx.drawImage(image, Math.round(a.x + pitch*i - size/2),
      Math.round(a.y + (l.y-a.y)*i/8 - size/2), size, size, 0, 0, size, size);
    // Sample below the printed key name, away from the keycap border.
    const pixels = ctx.getImageData(Math.floor(size*.19), Math.floor(size*.52),
      Math.ceil(size*.62), Math.ceil(size*.26)).data;
    let dark = 0;
    for (let p = 0; p < pixels.length; p += 4) {
      if (pixels[p+3] === 255 && Math.max(pixels[p],pixels[p+1],pixels[p+2]) < 195) dark++;
    }
    const candidate = dark * 4 / pixels.length >= .35;
    if (candidate) marked.push(keys[i]);
    const label = document.createElement("button");
    label.type = "button";
    label.className = "key-review-cell";
    tile.setAttribute("aria-hidden", "true");
    label.append(tile, keys[i] + (candidate ? " · 待核" : ""));
    el("keys-row-crops").append(label);
  }
  rowReviewDraft = {
    anchors:[
      {key:"A",x:a.x,y:a.y},
      {key:"L",x:l.x,y:l.y}
    ],
    algorithm:marked,
    confirmed:new Set(marked)
  };
  for (const cell of el("keys-row-crops").children) {
    const key = cell.textContent.trim()[0];
    cell.classList.toggle("selected", rowReviewDraft.confirmed.has(key));
    cell.addEventListener("click", () => {
      keyEditRevision++;
      keyGridReview = null;
      if (rowReviewDraft.confirmed.has(key)) rowReviewDraft.confirmed.delete(key);
      else rowReviewDraft.confirmed.add(key);
      cell.classList.toggle("selected", rowReviewDraft.confirmed.has(key));
      show("keys-row-confirm", true);
      updateRowDraftStatus();
    });
  }
  show("keys-row-confirm", true);
  text("keys-row-status", "深色内容候选 " + (marked.join("、") || "0 项") +
    "。点九格可纠正，再确认复核结果。");
});
el("keys-detail").addEventListener("change", () => {
  el("keys-image").style.maxWidth = el("keys-detail").checked ? "none" : "100%";
});
function clearKeyImage() {
  keyImageRevision++; keyImageEvidence = null; keyImageBusy = false;
  const image = el("keys-image");
  if (image.hasAttribute("src")) URL.revokeObjectURL(image.src);
  image.removeAttribute("src");
  image.style.maxWidth = "100%";
  el("keys-detail").checked = false;
  rowAnchors = null; rowReviewDraft = null; keyGridReview = null;
  el("keys-row-crops").replaceChildren();
  text("keys-row-status", "");
  show("keys-row-confirm", false);
  show("keys-row-start", false);
  show("keys-detail-toggle", false);
  el("keys-image-file").value = "";
  show("keys-image", false);
}
bind("keys-character", "input", () => {
  clearKeyImage();
  const saved = localStorage.getItem(keyProfileId());
  el("keys-list").value = saved || "";
  const receipt = localStorage.getItem(keyConfirmationId(el("keys-character").value.trim()));
  text("keys-status", saved ? "已载入此角色上次确认的键位" + (receipt ? "和确认凭证。" : "，请与游戏设置核对。") : "");
});
bind("keys-list", "input", () => text("keys-status", "修改尚未保存。"));
bind("keys-image-file", "change", async () => {
  const file = el("keys-image-file").files[0];
  clearKeyImage();
  if (!file) return;
  if (!["image/png","image/jpeg","image/webp"].includes(file.type)) {
    text("keys-status", "请选择 PNG、JPEG 或 WebP 图片。"); return;
  }
  if (file.size < 1 || file.size > 16777216) {
    text("keys-status", "键位截图必须在 16 MiB 以内。"); return;
  }
  const revision = keyImageRevision;
  keyImageBusy = true;
  const image = el("keys-image");
  image.src = URL.createObjectURL(file); show("keys-image", true);
  try {
    await image.decode();
    if (revision !== keyImageRevision) return;
    if (!image.naturalWidth || !image.naturalHeight || image.naturalWidth > 8192 ||
        image.naturalHeight > 8192 || image.naturalWidth * image.naturalHeight > 33554432) {
      throw new Error("键位截图尺寸超过 32 百万像素限制。");
    }
    const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
    if (revision !== keyImageRevision) return;
    keyImageEvidence = {
      sha256:[...new Uint8Array(digest)].map(value => value.toString(16).padStart(2,"0")).join(""),
      bytes:file.size, media_type:file.type, width:image.naturalWidth, height:image.naturalHeight
    };
    show("keys-detail-toggle", true);
    show("keys-row-start", true);
    text("keys-status", "截图已在浏览器内计算哈希；请人工核对技能和键位后保存。未自动识别技能。");
  } catch (error) {
    if (revision === keyImageRevision) { clearKeyImage(); text("keys-status", "截图读取失败：" + error.message); }
  } finally {
    if (revision === keyImageRevision) keyImageBusy = false;
    window.dispatchEvent(new Event("maple-key-editor-ready"));
  }
});
bind("keys-import", "change", async () => {
  const input = el("keys-import");
  const file = input.files[0];
  input.value = "";
  if (!file) return;
  const revision = ++keyEditRevision;
  try {
    if (file.size > 65536) throw new Error("请选择 64 KiB 以内的键位配置。");
    const source = new TextDecoder("utf-8", {fatal:true}).decode(await file.arrayBuffer());
    const profile = await api("input-profile", JSON.parse(source));
    if (revision !== keyEditRevision) return;
    const editor = el("keys-list"), character = el("keys-character");
    const representable = value => value === value.trim() && !/[\r\n]/.test(value);
    if (!representable(profile.profile_id) || profile.profile_id.length > character.maxLength ||
        profile.bindings.some(({skill, key}) => !representable(skill) || skill.includes("=") || !representable(key))) {
      throw new Error("此配置含当前编辑器无法完整保留的名称或键位。");
    }
    const draft = profile.bindings.map(({skill, key}) => skill + " = " + key).join("\n");
    if (draft.length > editor.maxLength) throw new Error("键位表超出当前编辑器的长度限制。");
    if (character.value.trim() !== profile.profile_id) clearKeyImage();
    character.value = profile.profile_id;
    editor.value = draft;
    text("keys-status", "已载入 " + profile.bindings.length + " 项草稿，核对后点击确认并保存。");
  } catch (error) {
    if (revision === keyEditRevision) text("keys-status", "导入失败：" + error.message);
  }
});
for (const id of ["keys-list", "keys-character"]) {
  el(id).addEventListener("input", () => { keyEditRevision++; });
}
bind("keys-form", "submit", async () => {
  const revision = ++keyEditRevision;
  const profile = el("keys-character").value.trim();
  const lines = el("keys-list").value.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
  if (!el("keys-character").value.trim()) {
    text("keys-status", "请填写区服和角色。"); return;
  }
  if (keyImageBusy) { text("keys-status", "截图仍在计算哈希，请稍后再保存。"); return; }
  const bindings = [];
  const result = [];
  for (const line of lines) {
    const split = line.indexOf("=");
    const skill = line.slice(0, split).trim(), key = line.slice(split + 1).trim();
    if (split < 1 || !skill || !key) {
      text("keys-status", "请按「技能名 = 键位」逐行填写。"); return;
    }
    bindings.push({key, skill});
    result.push(skill + " = " + key);
  }
  if (!bindings.length) {
    localStorage.setItem(keyProfileId(), "");
    localStorage.removeItem(keyConfirmationId(profile));
    text("keys-status", "已解除此角色的全部绑定；空表不生成确认凭证。");
    return;
  }
  const imageRevision = keyImageRevision;
  let reviewedGrid = false;
  try {
    const inputProfile = {schema_version:1, profile_id:profile, bindings};
    const receiptRequest = {
      schema_version:keyGridReview ? 2 : 1,
      profile:inputProfile,
      comparison_source:keyImageEvidence ? "browser_selected_image_digest" : "live_window_manual_comparison",
      source_image:keyImageEvidence,
      user_confirmed:true,
      automatic_skill_recognition:false
    };
    if (keyGridReview) receiptRequest.key_grid_review = keyGridReview;
    const receipt = await api("input-profile/confirmation", receiptRequest);
    if (revision !== keyEditRevision || imageRevision !== keyImageRevision) return;
    reviewedGrid = Boolean(receipt.key_grid_review);
    localStorage.setItem(keyProfileId(), result.join("\n"));
    localStorage.setItem(keyConfirmationId(profile), JSON.stringify(receipt));
  } catch (error) {
      if (revision !== keyEditRevision || imageRevision !== keyImageRevision) return;
      const messages = {
        "input profile contains duplicate normalized keys":"同一个键位出现了两次，请核对。",
        "input profile contains duplicate normalized skills":"同一个技能出现了两次，请核对。"
      };
      text("keys-status", messages[error.message] || "键位未保存：" + error.message);
      return;
  }
  text("keys-status", "已确认并保存 " + result.length + " 项绑定和独立确认凭证" +
    (reviewedGrid ? "，九格人工复核已写入" : "") + "；未自动识别技能。");
});

function keyResult(receipt) {
  if (!receipt.events.includes("attack")) return receipt.reason;
  const hits = receipt.events.filter(event => event === "attack_hit").length;
  return "本步直接命中 " + hits + " 段";
}
el("sim-key").addEventListener("keydown", async event => {
  if (event.key === "Tab" || event.isComposing) return;
  event.preventDefault();
  if (event.repeat || simBusy || !sim) return;
  if ((event.ctrlKey && event.key !== "Control") || (event.altKey && event.key !== "Alt") ||
      (event.metaKey && event.key !== "Meta") || (event.shiftKey && event.key !== "Shift")) {
    text("sim-key-status", "当前试放支持单键。"); return;
  }
  const profile = el("sim-profile").value.trim();
  const saved = localStorage.getItem("maple.keybindings.v1." + profile);
  if (!profile || saved === null) { text("sim-key-status","请先在角色键位页确认该角色。"); return; }
  const bindings = Object.create(null);
  for (const line of saved.split("\n").filter(Boolean)) {
    const split = line.indexOf("=");
    bindings[line.slice(split + 1).trim()] = line.slice(0, split).trim();
  }
  const key = event.key === " " ? "Space" : event.key;
  simBusy = true;
  try {
    const data = await api("sessions/" + sim.id + "/key-step", {revision:sim.revision, key, bindings, profile_id:profile});
    drawSim(data);
    text("sim-key-status", key + " · " + (data.receipt.accepted ? "已执行" : "未执行") + " · " + keyResult(data.receipt));
  } catch(error) { fail(error); }
  finally { simBusy = false; }
});
bind("sim-key-history", "click", async () => {
  const id = sim.id;
  const rows = await api("sessions/" + id + "/key-log");
  if (sim.id !== id) return;
  text("sim-key-log", rows.map(r => (r.profile_id ? r.profile_id + " · " : "") + "第 " + r.sequence + " 帧 · " + r.key_name + " → " + (r.skill || "未绑定") + " · " + keyResult(r) + " " + r.events.join("、")).join("\n") || "暂无按键记录");
  show("sim-key-log", true);
});

// Workspace key-profile history. Reads never restore execution authorization.
(() => {
  const node = name => el("keys-" + name);
  const set = (name, value) => text("keys-" + name, value);
  const reveal = (name, value) => show("keys-" + name, value);
  const inView = () => location.hash === "#keys";
  const id = value => typeof value === "string" && /^[0-9a-f]{32}$/.test(value);
  const digest = value => typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
  const fixedReference = value => value?.schema_version === 1 && value.reference_only === true && value.execution_authorized === false;
  const requestId = () => crypto.randomUUID().replaceAll("-", "");
  const clone = value => JSON.parse(JSON.stringify(value));
  const jsonOrder = value => Array.isArray(value) ? value.map(jsonOrder) : value && typeof value === "object" ?
    Object.fromEntries(Object.keys(value).sort().map(key => [key,jsonOrder(value[key])])) : value;
  const sameJson = (left,right) => JSON.stringify(jsonOrder(left)) === JSON.stringify(jsonOrder(right));
  const imageEvidence = source => ({sha256:source.image.png_sha256,bytes:source.image.bytes,
    media_type:"image/png",width:source.image.width,height:source.image.height});
  let library = null, parent = null, activeSource = null, selected = null, selectedImage = null;
  let candidate = null, candidateImage = null, candidateUrl = "", detailUrl = "";
  let generation = 0, historyGeneration = 0, detailGeneration = 0, sourceGeneration = 0, reading = false, saving = false, sourceSaving = false;
  let imageIntent = 0, editorImageLoad = null;
  let pendingVersion = null, pendingSource = null;
  const editorStamp = () => JSON.stringify({revision:keyEditRevision,imageRevision:keyImageRevision,
    role:node("character").value,bindings:node("list").value,image:keyImageEvidence,grid:keyGridReview,
    client:node("client-version").value,layout:node("layout-version").value});
  function newImageIntent() {
    imageIntent++;
    // Invalidate the old decode before the next request freezes its editor
    // stamp. A late decode must not change that newer request's revision.
    if (editorImageLoad?.revision === keyImageRevision) { clearKeyImage(); activeSource = null; }
    editorImageLoad = null;
    return imageIntent;
  }

  async function jsonRequest(path, body) {
    const controller = new AbortController(), timeout = setTimeout(() => controller.abort(), 10000);
    try {
      const response = await fetch("/api/" + path, {method:body === undefined ? "GET" : "POST",cache:"no-store",
        credentials:"same-origin",signal:controller.signal,
        ...(body === undefined ? {} : {headers:{"Content-Type":"application/json"},body:JSON.stringify(body)})});
      let data;
      try { data = await response.json(); } catch { throw new Error("响应未能完整读取，请重新核对保存记录。"); }
      if (!response.ok) {
        const error = new Error(typeof data.detail === "string" ? data.detail : "请求未能完成。");
        error.status = response.status; error.code = data.code; throw error;
      }
      return data;
    } finally { clearTimeout(timeout); }
  }
  function validSource(source) {
    const picture = source?.image, window = source?.window;
    return fixedReference(source) && id(source.id) && source.kind === "desktop_preview_reference" &&
      id(source.preview_id) && digest(source.source_sha256) && digest(source.window_sha256) &&
      ["ready","expired","consumed"].includes(source.preview_state_at_save) &&
      typeof source.captured_at_utc === "string" && typeof source.created_at_utc === "string" &&
      window && typeof window.title === "string" && typeof window.process_started_100ns === "string" &&
      /^(0|[1-9][0-9]{0,19})$/.test(window.process_started_100ns) && BigInt(window.process_started_100ns) < 2n ** 64n &&
      Array.isArray(window.client_bounds) && window.client_bounds.length === 4 && window.client_bounds.every(Number.isSafeInteger) &&
      picture && digest(picture.png_sha256) && digest(picture.rgb_sha256) && Number.isSafeInteger(picture.bytes) &&
      picture.bytes > 0 && picture.bytes <= 8388608 && Number.isSafeInteger(picture.width) && Number.isSafeInteger(picture.height) &&
      picture.width > 0 && picture.width <= 1920 && picture.height > 0 && picture.height <= 1080 &&
      picture.width === window.client_bounds[2] - window.client_bounds[0] && picture.height === window.client_bounds[3] - window.client_bounds[1];
  }
  function validVersion(version) {
    const receipt = version?.confirmation, profile = receipt?.profile;
    return fixedReference(version) && id(version.id) && id(version.profile_id) && digest(version.version_sha256) &&
      Number.isSafeInteger(version.revision) && version.revision > 0 && version.parent_revision === version.revision - 1 &&
      typeof version.created_at_utc === "string" && version.context_provenance === "user_declared" &&
      version.context && typeof version.context.role_label === "string" &&
      [version.context.client_version,version.context.layout_version].every(value => value === null || typeof value === "string") &&
      digest(version.confirmation_sha256) && Number.isSafeInteger(version.confirmation_bytes) && version.confirmation_bytes > 0 &&
      version.confirmation_bytes <= 131072 && receipt?.kind === "user_confirmed_input_binding_profile" &&
      receipt.scope === "manual_visible_comparison_only" && [1,2].includes(receipt.schema_version) &&
      receipt.confirmation?.user_confirmed === true && receipt.recognition?.automatic_skill_recognition === false &&
      profile?.schema_version === 1 && profile.profile_id === version.context.role_label && Array.isArray(profile.bindings) &&
      profile.bindings.length > 0 && profile.bindings.length <= 128 &&
      profile.bindings.every(item => typeof item.key === "string" && typeof item.skill === "string") &&
      ((version.source_id === null && version.source_sha256 === null && version.source_bytes_saved === false) ||
       (id(version.source_id) && digest(version.source_sha256) && version.source_bytes_saved === true));
  }
  function validCatalog(value) {
    return fixedReference(value) && value.scope === "local_manual_key_profile_history" && value.available === true &&
      Array.isArray(value.sources) && value.sources.length <= 32 && value.sources.every(validSource) &&
      Array.isArray(value.profiles) && value.profiles.length <= 32 && value.profiles.every(profile =>
        id(profile.id) && typeof profile.role_label === "string" && Number.isSafeInteger(profile.latest_revision) &&
        profile.latest_revision > 0 && id(profile.latest_version_id) && digest(profile.latest_version_sha256) &&
        Array.isArray(profile.versions) && profile.versions.length <= 128 && profile.versions.every(version =>
          id(version.id) && Number.isSafeInteger(version.revision) && version.revision > 0 && digest(version.version_sha256))) &&
      value.inventory && ["source_slots","version_slots","profile_count","total_bytes"].every(key =>
        Number.isSafeInteger(value.inventory[key]) && value.inventory[key] >= 0) &&
      Number.isSafeInteger(value.inventory.unknown_entries) && value.inventory.unknown_entries >= 0;
  }
  async function png(path, picture) {
    const controller = new AbortController(), timeout = setTimeout(() => controller.abort(), 10000);
    try {
      const response = await fetch(path, {cache:"no-store",credentials:"same-origin",signal:controller.signal});
      if (!response.ok || response.headers.get("content-type")?.split(";")[0] !== "image/png") throw new Error("来源原图不可读取。");
      const length = response.headers.get("content-length");
      if (length !== null && (!/^[0-9]+$/.test(length) || Number(length) !== picture.bytes)) throw new Error("来源原图大小不一致。");
      const reader = response.body.getReader(), chunks = []; let count = 0;
      try {
        while (true) {
          const next = await reader.read(); if (next.done) break;
          count += next.value.byteLength;
          if (count > picture.bytes || count > 8388608) { await reader.cancel(); throw new Error("来源原图超过保存的大小。"); }
          chunks.push(next.value);
        }
      } finally { reader.releaseLock(); }
      if (count !== picture.bytes) throw new Error("来源原图未能完整读取。");
      const bytes = new Uint8Array(count); let offset = 0;
      for (const chunk of chunks) { bytes.set(chunk,offset); offset += chunk.length; }
      const hash = [...new Uint8Array(await crypto.subtle.digest("SHA-256",bytes))].map(value => value.toString(16).padStart(2,"0")).join("");
      if (hash !== picture.png_sha256) throw new Error("来源原图与保存摘要不一致。");
      return new Blob([bytes], {type:"image/png"});
    } finally { clearTimeout(timeout); }
  }
  function currentSource() {
    return activeSource && activeSource.imageRevision === keyImageRevision &&
      JSON.stringify(keyImageEvidence) === JSON.stringify(imageEvidence(activeSource.source)) ? activeSource.source : null;
  }
  function renderControls() {
    node("library-save").disabled = saving || sourceSaving || keyImageBusy;
    node("library-save").textContent = pendingVersion ? "重试上次保存（保留当前草稿）" : "确认并保存到工作区";
    node("library-refresh").disabled = reading;
    node("reference-read").disabled = sourceSaving;
    node("reference-save").disabled = sourceSaving || !candidate || !candidateImage;
    node("reference-save").textContent = pendingSource ? "重试保存这张参考图" : "保留这张参考图并用于核对";
    node("library-load").disabled = saving || sourceSaving || !selected || (selected.source_id !== null && !selectedImage);
  }
  function renderCatalog() {
    const list = node("library-list"); list.replaceChildren();
    const sourceList = node("library-sources"); sourceList.replaceChildren();
    for (const source of library.sources) {
      const card = document.createElement("article"); card.className = "key-profile-card";
      const label = document.createElement("p"); label.textContent = source.window.title + " · " + source.captured_at_utc;
      const button = document.createElement("button"); button.type = "button"; button.className = "button subtle";
      button.textContent = "将这张参考图载入编辑器"; button.dataset.sourceId = source.id;
      button.addEventListener("click",() => openSource(source.id,source.source_sha256));
      card.append(label,button); sourceList.append(card);
    }
    for (const profile of library.profiles) {
      const card = document.createElement("article"); card.className = "key-profile-card";
      const heading = document.createElement("h3"); heading.textContent = profile.role_label;
      const note = document.createElement("p"); note.className = "field-help";
      note.textContent = "档案 " + profile.id.slice(0,8) + " · 已保存 " + profile.latest_revision + " 个版本";
      card.append(heading,note);
      for (const version of [...profile.versions].sort((a,b) => b.revision - a.revision)) {
        const button = document.createElement("button"); button.type = "button"; button.className = "button subtle";
        button.textContent = "查看版本 " + version.revision; button.dataset.versionId = version.id;
        button.addEventListener("click", () => showVersion(version.id));
        card.append(button);
      }
      list.append(card);
    }
    set("library-status", library.profiles.length ? "保存记录已读取。请选择明确的版本查看或载入草稿。" : "还没有工作区角色档案。核对键位后点击“确认并保存到工作区”。");
    const inventory = library.inventory;
    set("library-capacity", "参考图 " + inventory.source_slots + "/32 · 版本 " + inventory.version_slots + "/128 · 已占用 " +
      (inventory.total_bytes / 1048576).toFixed(2) + " MiB / 128 MiB" + (inventory.unknown_entries ?
      "。另有 " + inventory.unknown_entries + " 项未完成或无法核验的记录，现场保留并计入容量。" : ""));
  }
  async function refreshLibrary() {
    if (!inView()) return;
    const epoch = generation, serial = ++historyGeneration;
    reading = true; renderControls();
    try {
      const value = await jsonRequest("key-profiles");
      if (epoch !== generation || serial !== historyGeneration || !inView()) return;
      if (!validCatalog(value)) throw new Error("保存记录的格式或范围无法核验。");
      library = value; renderCatalog();
      if (pendingVersion) {
        const pending = pendingVersion;
        try {
          const result = await jsonRequest("key-profiles/versions/" + pending.body.request_id);
          if (epoch !== generation || serial !== historyGeneration || pendingVersion !== pending) return;
          acceptSavedVersion(result,pending,false); pendingVersion = null;
        } catch (error) {
          if (epoch === generation && pendingVersion === pending && error.status !== 404) set("library-draft-status","上次保存仍未能核对：" + error.message);
        }
      }
    } catch (error) { if (epoch === generation) set("library-status","读取失败：" + error.message); }
    finally { if (serial === historyGeneration) reading = false; renderControls(); }
  }
  async function showVersion(versionId) {
    if (!inView()) return;
    const epoch = generation, serial = ++detailGeneration;
    selected = null; selectedImage = null; reveal("library-detail",false); renderControls();
    try {
    const value = await jsonRequest("key-profiles/versions/" + versionId);
    if (epoch !== generation || serial !== detailGeneration || !inView()) return;
    if (!validVersion(value) || value.id !== versionId) throw new Error("该版本无法核验，未载入。");
    let source = null, picture = null;
    if (value.source_id !== null) {
      source = await jsonRequest("key-profiles/sources/" + value.source_id);
      if (!validSource(source) || source.id !== value.source_id || source.source_sha256 !== value.source_sha256 ||
          JSON.stringify(imageEvidence(source)) !== JSON.stringify(Object.fromEntries(Object.keys(imageEvidence(source)).map(key => [key,value.confirmation.source_image?.[key]])))) {
        throw new Error("版本与来源画面不一致，未载入。");
      }
      picture = await png("/api/key-profiles/sources/" + source.id + "/image.png",source.image);
    }
    if (epoch !== generation || serial !== detailGeneration || !inView()) return;
    if (detailUrl) URL.revokeObjectURL(detailUrl); detailUrl = "";
    reveal("library-detail-image",false); node("library-detail-image").removeAttribute("src");
    if (picture) {
      detailUrl = URL.createObjectURL(picture); node("library-detail-image").src = detailUrl;
      await node("library-detail-image").decode();
      if (epoch !== generation || serial !== detailGeneration || !inView()) return;
      if (node("library-detail-image").naturalWidth !== source.image.width || node("library-detail-image").naturalHeight !== source.image.height) throw new Error("来源画面尺寸不一致。");
      reveal("library-detail-image",true);
    }
    selected = value; selectedImage = source ? {source,blob:picture} : null;
    set("library-detail-heading",value.context.role_label + " · 版本 " + value.revision);
    set("library-detail-context","保存于 " + value.created_at_utc + " · 用户填写的客户端版本：" + (value.context.client_version || "未填写") +
      " · 布局说明：" + (value.context.layout_version || "未填写"));
    set("library-detail-source",source ? "来源窗口：“" + source.window.title + "” · 采集于 " + source.captured_at_utc +
      " · " + source.image.width + " × " + source.image.height + "。这是历史参考图。" :
      "这一版本没有保存来源图片原件；原人工确认记录和可能存在的浏览器图片摘要仍保留。");
    set("library-detail-bindings",value.confirmation.profile.bindings.map(item => item.skill + " = " + item.key).join("\n") +
      (value.confirmation.key_grid_review ? "\n\n九格人工复核：\n" + pretty(value.confirmation.key_grid_review.player_review) : ""));
    node("library-download").href = "/api/key-profiles/versions/" + value.id + "/confirmation.json";
    reveal("library-detail",true); renderControls();
    } catch (error) {
      if (epoch === generation && serial === detailGeneration && inView()) set("library-status",error.message);
    }
  }
  async function useSource(source, blob, current) {
    if (!current()) return false;
    if (!validSource(source)) throw new Error("参考图来源无法核验。");
    clearKeyImage(); keyEditRevision++;
    const revision = keyImageRevision, role = node("character").value;
    const load = {revision}; editorImageLoad = load;
    keyImageBusy = true; activeSource = null; renderControls();
    const image = node("image"); image.src = URL.createObjectURL(blob); reveal("image",true);
    try {
      await image.decode();
      if (!current() || editorImageLoad !== load || revision !== keyImageRevision || role !== node("character").value) return false;
      if (image.naturalWidth !== source.image.width || image.naturalHeight !== source.image.height) throw new Error("参考图尺寸无法核验。");
      keyImageEvidence = imageEvidence(source);
      activeSource = {source:clone(source),imageRevision:revision};
      reveal("detail-toggle",true); reveal("row-start",true);
      set("reference-status","已选用工作区参考图 · “" + source.window.title + "” · " + source.captured_at_utc +
        "。它保留当时的画面，当前角色与键位仍需人工核对。");
      set("status","参考图已载入，尚未确认或保存键位。");
      return true;
    } catch (error) {
      if (!current() || editorImageLoad !== load || revision !== keyImageRevision) return false;
      clearKeyImage(); throw error;
    } finally {
      if (editorImageLoad === load) { editorImageLoad = null; if (revision === keyImageRevision) keyImageBusy = false; }
      renderControls();
    }
  }
  async function openSource(sourceId, sourceHash) {
    if (!inView() || sourceSaving || saving) return;
    const intent = newImageIntent();
    const epoch = generation, serial = ++sourceGeneration, stamp = editorStamp();
    const current = () => epoch === generation && serial === sourceGeneration && intent === imageIntent && inView();
    try {
    const source = await jsonRequest("key-profiles/sources/" + sourceId);
    if (!validSource(source) || source.id !== sourceId || source.source_sha256 !== sourceHash) throw new Error("参考图来源无法核验。");
    const picture = await png("/api/key-profiles/sources/" + sourceId + "/image.png",source.image);
    if (!current() || stamp !== editorStamp()) return;
    await useSource(source,picture,current);
    } catch (error) { if (current()) set("reference-status",error.message); }
  }
  async function readPreview() {
    if (!inView() || sourceSaving) return;
    newImageIntent();
    const epoch = generation, serial = ++sourceGeneration;
    candidate = null; candidateImage = null; pendingSource = null; reveal("reference-candidate",false); renderControls();
    set("reference-status","正在读取已有预览；不会采集新画面…");
    try {
      const data = await jsonRequest("desktop-observation"), preview = data.preview;
      if (epoch !== generation || serial !== sourceGeneration || !inView()) return;
      if (!preview || !id(preview.id) || !["ready","expired","consumed"].includes(preview.state) || preview.busy !== false ||
          preview.terminal !== true || !digest(preview.window_sha256) || !preview.image || !digest(preview.image.png_sha256) ||
          !Number.isSafeInteger(preview.image.bytes) || preview.image.bytes <= 0 || preview.image.bytes > 8388608 ||
          preview.input_enabled !== false || preview.recognition_enabled !== false || preview.model_calls !== 0 ||
          typeof preview.window?.title !== "string") throw new Error("没有可保存的完整预览。请先到窗口观察明确选择窗口并读取一帧。");
      const picture = await png("/api/desktop-observation/previews/" + preview.id + "/image.png",preview.image);
      if (epoch !== generation || serial !== sourceGeneration || !inView()) return;
      if (candidateUrl) URL.revokeObjectURL(candidateUrl); candidateUrl = URL.createObjectURL(picture);
      node("reference-image").src = candidateUrl; await node("reference-image").decode();
      if (epoch !== generation || serial !== sourceGeneration || !inView()) return;
      if (node("reference-image").naturalWidth !== preview.image.width || node("reference-image").naturalHeight !== preview.image.height) throw new Error("预览尺寸不一致。");
      candidate = clone(preview); candidateImage = picture;
      set("reference-caption","窗口：“" + preview.window.title + "” · " + preview.captured_at_utc + " · " + preview.image.width + " × " + preview.image.height +
        "。保存这张固定参考图不会确认当前窗口，也不会延长观察确认期限。");
      reveal("reference-candidate",true); set("reference-status","请核对上面的画面，再决定是否保留为键位参考图。");
    } catch (error) { if (epoch === generation && serial === sourceGeneration) set("reference-status",error.message); }
    finally { renderControls(); }
  }
  async function saveSource() {
    if (sourceSaving || !candidate || !candidateImage || !inView()) return;
    const intent = newImageIntent();
    const epoch = generation, serial = sourceGeneration, stamp = editorStamp();
    const current = () => epoch === generation && serial === sourceGeneration && intent === imageIntent && inView();
    const pending = pendingSource || {body:{request_id:requestId(),preview_id:candidate.id,
      expected_window_sha256:candidate.window_sha256,expected_png_sha256:candidate.image.png_sha256,confirmed:true},blob:candidateImage};
    pendingSource = pending; sourceSaving = true; renderControls();
    try {
      const source = await jsonRequest("key-profiles/sources",pending.body);
      if (!validSource(source) || source.id !== pending.body.request_id || source.preview_id !== pending.body.preview_id ||
          source.window_sha256 !== pending.body.expected_window_sha256 || source.image.png_sha256 !== pending.body.expected_png_sha256) throw new Error("参考图保存响应不匹配。");
      pendingSource = null;
      if (!current()) return;
      if (stamp === editorStamp()) await useSource(source,pending.blob,current);
      else set("reference-status","参考图已保存；编辑内容已变化，未替换当前核对图片。");
      reveal("reference-candidate",false); candidate = null; candidateImage = null;
      await refreshLibrary();
    } catch (error) {
      if (error.status >= 400 && error.status < 500) pendingSource = null;
      if (current()) set("reference-status",pendingSource ? "保存结果未确认。可明确重试同一次保存，不会再次采集：" + error.message : "参考图未保存：" + error.message);
    } finally { sourceSaving = false; renderControls(); }
  }
  function freezeDraft() {
    if (keyImageBusy) throw new Error("参考图还在读取，请稍后再确认。");
    const role = node("character").value.trim();
    if (!role) throw new Error("请填写区服与角色名。");
    const lines = node("list").value.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
    const bindings = lines.map(line => {
      const split = line.indexOf("="), skill = line.slice(0,split).trim(), key = line.slice(split+1).trim();
      if (split < 1 || !skill || !key) throw new Error("请按「技能名 = 键位」逐行填写。");
      return {key,skill};
    });
    if (!bindings.length) throw new Error("工作区版本需要至少一项已核对的键位。空表不会覆盖历史。");
    const request = {schema_version:keyGridReview ? 2 : 1,profile:{schema_version:1,profile_id:role,bindings},
      comparison_source:keyImageEvidence ? "browser_selected_image_digest" : "live_window_manual_comparison",
      source_image:keyImageEvidence ? clone(keyImageEvidence) : null,user_confirmed:true,automatic_skill_recognition:false};
    if (keyGridReview) request.key_grid_review = clone(keyGridReview);
    const context = {role_label:role,client_version:node("client-version").value.trim() || null,layout_version:node("layout-version").value.trim() || null};
    return {stamp:editorStamp(),request,context,source:currentSource(),parent:parent?.role === role ? clone(parent) : null};
  }
  function acceptSavedVersion(value, pending, synchronize = true) {
    if (!validVersion(value) || value.id !== pending.body.request_id ||
        value.profile_id !== (pending.body.profile_id || pending.body.request_id) ||
        !sameJson(value.confirmation,pending.body.confirmation) || !sameJson(value.context,pending.body.context) ||
        value.source_id !== pending.body.source_id || value.source_sha256 !== pending.body.expected_source_sha256 ||
        value.parent_revision !== pending.body.parent_revision) {
      throw new Error("保存响应与提交的版本不一致，请重新读取记录。");
    }
    if (!synchronize) {
      set("library-draft-status","上次保存已找到：版本 " + value.revision + "。此次读取没有覆盖或重新确认编辑器；可查看后载入草稿。");
      return;
    }
    if (pending.stamp !== editorStamp()) {
      set("library-draft-status","先前提交的版本 " + value.revision + " 已保存；当前编辑未被替换或确认。请先查看保存版本后再继续。");
      return;
    }
    const profile = value.confirmation.profile;
    localStorage.setItem("maple.keybindings.v1." + profile.profile_id,profile.bindings.map(item => item.skill + " = " + item.key).join("\n"));
    localStorage.setItem(keyConfirmationId(profile.profile_id),JSON.stringify(value.confirmation));
    parent = {id:value.profile_id,revision:value.revision,role:profile.profile_id};
    set("library-draft-status","已保存工作区版本 " + value.revision + (value.source_bytes_saved ? "，原参考图已关联。" : "；这一版本未保存图片原件。") +
      "此浏览器的手动确认记录也已同步；历史记录不授权操作窗口。");
    set("status","已确认并保存 " + profile.bindings.length + " 项绑定到工作区版本 " + value.revision + "；未自动识别技能。");
  }
  async function saveVersion() {
    if (saving || sourceSaving || !inView()) return;
    const epoch = generation; saving = true; renderControls();
    try {
      if (!pendingVersion) {
        const draft = freezeDraft();
        const confirmation = await jsonRequest("input-profile/confirmation",draft.request);
        if (epoch !== generation || !inView() || draft.stamp !== editorStamp()) {
          if (inView()) set("library-draft-status","确认期间草稿已变化，本次未保存到工作区。请重新核对。");
          return;
        }
        pendingVersion = {stamp:draft.stamp,body:{request_id:requestId(),profile_id:draft.parent?.id || null,
          parent_revision:draft.parent?.revision || 0,source_id:draft.source?.id || null,expected_source_sha256:draft.source?.source_sha256 || null,
          confirmation,context:draft.context,confirmed:true}};
      }
      const pending = pendingVersion;
      const value = await jsonRequest("key-profiles/versions",pending.body);
      if (epoch !== generation || !inView()) return;
      acceptSavedVersion(value,pending); pendingVersion = null;
      await refreshLibrary();
    } catch (error) {
      if (error.status >= 400 && error.status < 500) pendingVersion = null;
      if (epoch === generation) {
        const message = error.code === "revision_conflict" ? "档案已有新版本。请读取保存记录、载入需要的版本后重新核对，原草稿仍保留。" :
          ({"input profile contains duplicate normalized keys":"同一个键位出现了两次，请核对。",
            "input profile contains duplicate normalized skills":"同一个技能出现了两次，请核对。"}[error.message] || error.message);
        set("library-draft-status",pendingVersion ? "保存结果尚未确认。可读取保存记录或明确重试上次请求；当前草稿不会被晚到响应替换。" : "未保存：" + message);
      }
    } finally { saving = false; renderControls(); }
  }
  async function loadDraft() {
    if (!selected || saving || sourceSaving || !inView()) return;
    const intent = newImageIntent(), epoch = generation;
    const current = () => epoch === generation && intent === imageIntent && inView();
    try {
    const value = clone(selected), picture = selectedImage, profile = value.confirmation.profile;
    const representable = value => value === value.trim() && !/[\r\n]/.test(value);
    const lines = profile.bindings.map(item => item.skill + " = " + item.key).join("\n");
    if (!representable(profile.profile_id) || profile.profile_id.length > node("character").maxLength || lines.length > node("list").maxLength ||
        profile.bindings.some(item => !representable(item.skill) || item.skill.includes("=") || !representable(item.key))) throw new Error("此版本不能由当前编辑器完整表达，未载入。");
    clearKeyImage(); keyEditRevision++;
    node("character").value = profile.profile_id; node("list").value = lines;
    node("client-version").value = value.context.client_version || ""; node("layout-version").value = value.context.layout_version || "";
    parent = {id:value.profile_id,revision:value.revision,role:profile.profile_id}; activeSource = null;
    if (picture) await useSource(picture.source,picture.blob,current);
    if (!current() || node("character").value !== profile.profile_id || node("list").value !== lines ||
        node("client-version").value !== (value.context.client_version || "") || node("layout-version").value !== (value.context.layout_version || "")) return;
    set("library-draft-status","版本 " + value.revision + " 已载入草稿。请核对当前角色、来源和键位后重新确认；旧浏览器确认记录未被覆盖。");
    set("status","已载入 " + profile.bindings.length + " 项历史草稿，尚未确认。所有旧版本继续保留。");
    renderControls();
    } catch (error) { if (current()) set("library-draft-status",error.message); }
  }
  node("library-refresh").addEventListener("click",() => refreshLibrary());
  node("library-save").addEventListener("click",() => saveVersion());
  node("reference-read").addEventListener("click",() => readPreview());
  node("reference-save").addEventListener("click",() => saveSource());
  node("library-load").addEventListener("click",() => loadDraft());
  for (const name of ["character","list","client-version","layout-version","image-file","import"]) {
    node(name).addEventListener(name === "image-file" || name === "import" ? "change" : "input",() => {
      if (parent && parent.role !== node("character").value.trim()) parent = null;
      set("library-draft-status","当前修改尚未保存到工作区；历史版本和先前确认记录继续保留。");
      renderControls();
      if (["character","image-file","import"].includes(name)) queueMicrotask(() => {
        if (!currentSource()) set("reference-status","当前编辑器未关联工作区参考图。已有原图仍在保存记录中，可明确选择后载入。");
        renderControls();
      });
    });
  }
  function navigate() {
    newImageIntent();
    generation++; historyGeneration++; detailGeneration++; sourceGeneration++; reading = false;
    candidate = null; candidateImage = null; pendingSource = null;
    reveal("reference-candidate",false); renderControls();
    if (inView()) refreshLibrary();
  }
  window.addEventListener("hashchange",navigate);
  window.addEventListener("maple-key-editor-ready",renderControls);
  window.addEventListener("pagehide",() => { newImageIntent(); generation++; historyGeneration++; detailGeneration++; sourceGeneration++; });
  navigate();
})();
