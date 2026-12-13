"use strict";
// Read only the original event and PNG selected inside one registered ordinary run.
(() => {
  const idPattern = /^[0-9a-f]{32}$/, hashPattern = /^[0-9a-f]{64}$/;
  const categories = {all:"全部事件", attack:"攻击 / 技能", navigation:"移动 / 换层", other:"其他动作", terminal:"终态"};
  const actions = {idle:"等待", move:"移动", jump:"跳跃", attack:"攻击", jump_attack:"跳跃攻击",
    loot:"拾取", potion_hp:"生命药水", potion_mp:"魔力药水", buff:"增益", heal:"治疗",
    interact:"交互", portal:"换图", climb:"攀爬", cast:"技能"};
  const pageSize = 16, maximumPngBytes = 64 * 1024 * 1024;
  const entryFields = ["event_id", "event_type", "sequence", "category", "action_kind", "reason",
    "visual_effect", "execution_accepted", "observation_sequence", "observation_timestamp_ms", "trace_row_sha256"];
  let generation = 0, listRevision = 0, eventRevision = 0;
  let source = null, targetRevision = -1, page = null, eventDetail = null;
  let offset = 0, category = "all", eventId = "", loading = false;
  const urls = new Set();
  const object = value => value !== null && typeof value === "object" && !Array.isArray(value);
  const hash = value => typeof value === "string" && hashPattern.test(value);
  const integer = value => Number.isSafeInteger(value) && value >= 0;
  const maybeInteger = value => value === null || integer(value);
  const maybeString = value => value === null || typeof value === "string";
  const display = value => value === null || value === undefined || value === "" ? "未记录" : String(value);
  const contractError = () => new Error("事件原件与当前任务、登记或所选事件不一致，未显示这些内容。");
  const producerMatches = value => object(value) && value.kind === "workbench_offline_run" &&
    value.scope === "project_owned_synthetic_fixture" && value.real_client_result === false;
  const manifestMatches = (a, b) => object(a) && object(b) && a.schema_version === b.schema_version &&
    a.sha256 === b.sha256 && a.bytes === b.bytes;
  const current = context => activeView === "runs" && evidence === "events" && source === context.source &&
    selected === context.source.attempt_id && selectionRevision === context.selection && generation === context.generation;
  const context = () => ({source, selection:targetRevision, generation});
  const sameEvent = (a, b) => entryFields.every(key => a[key] === b[key]);
  const sameValue = (a, b) => {
    if (a === b) return true;
    if (Array.isArray(a) || Array.isArray(b)) return Array.isArray(a) && Array.isArray(b) &&
      a.length === b.length && a.every((value, index) => sameValue(value, b[index]));
    if (!object(a) || !object(b)) return false;
    const keys = Object.keys(a);
    return keys.length === Object.keys(b).length && keys.every(key => Object.hasOwn(b, key) && sameValue(a[key], b[key]));
  };
  const eventCategory = kind => ["attack", "jump_attack", "cast"].includes(kind) ? "attack" :
    ["move", "jump", "climb", "portal"].includes(kind) ? "navigation" : "other";

  function registration(data) {
    const record = data?.evidence_registration, receipt = record?.receipt;
    if (!object(data) || typeof data.id !== "string" || !idPattern.test(data.id) || data.id !== selected ||
        data.kind !== "run" || data.state !== "finished" || !object(record) || record.state !== "registered" ||
        record.attempt_id !== data.id || record.referenced_by_job_id !== data.id || !object(receipt) ||
        receipt.schema_version !== 1 || receipt.kind !== "saved_workbench_run_evidence_registration" ||
        receipt.attempt_id !== data.id || receipt.source_job_id !== data.id || !hash(receipt.registration_sha256) ||
        !producerMatches(receipt.producer) || !object(receipt.source_manifest) ||
        receipt.source_manifest.schema_version !== 2 || !hash(receipt.source_manifest.sha256) ||
        !integer(receipt.source_manifest.bytes) || receipt.source_manifest.bytes === 0 ||
        !object(receipt.trace) || !integer(receipt.trace.rows) || receipt.trace.rows > 2500 ||
        !Array.isArray(receipt.files)) throw contractError();
    const files = new Map();
    for (const item of receipt.files) {
      if (!object(item) || typeof item.path !== "string" || !hash(item.sha256) || !integer(item.bytes) || files.has(item.path)) throw contractError();
      files.set(item.path, {sha256:item.sha256, bytes:item.bytes});
    }
    if (!files.has("trace.jsonl") || !files.has("summary.json")) throw contractError();
    return {attempt_id:data.id, registration_sha256:receipt.registration_sha256,
      source_manifest:{...receipt.source_manifest}, trace_sha256:files.get("trace.jsonl").sha256,
      summary_sha256:files.get("summary.json").sha256, trace_rows:receipt.trace.rows, files};
  }

  function checkedHeader(value, kind, bound) {
    const operations = ["simulator_runs", "model_calls", "replays", "reinference_runs", "game_inputs", "attempts_created"];
    if (!object(value) || value.schema_version !== 1 || value.kind !== kind || value.read_only !== true ||
        value.scope !== "read_only_saved_bytes_no_replay_or_reinference" || value.attempt_id !== bound.attempt_id ||
        value.registration_sha256 !== bound.registration_sha256 || !producerMatches(value.producer) ||
        !manifestMatches(value.source_manifest, bound.source_manifest) || value.trace_sha256 !== bound.trace_sha256 ||
        value.summary_sha256 !== bound.summary_sha256 || !object(value.operations_performed) ||
        !operations.every(key => value.operations_performed[key] === 0)) throw contractError();
  }

  function checkedEntry(value, bound) {
    if (!object(value) || !integer(value.sequence) || !entryFields.every(key => Object.hasOwn(value, key)) ||
        !maybeString(value.action_kind) || !maybeString(value.reason) || !maybeString(value.visual_effect) ||
        !(value.execution_accepted === null || typeof value.execution_accepted === "boolean") ||
        !maybeInteger(value.observation_sequence) || !maybeInteger(value.observation_timestamp_ms)) throw contractError();
    if (value.event_type === "terminal") {
      if (value.event_id !== "terminal" || value.sequence !== bound.trace_rows || value.category !== "terminal" ||
          value.action_kind !== null || value.execution_accepted !== null || value.visual_effect !== null || value.trace_row_sha256 !== null) throw contractError();
    } else if (value.event_type !== "action" || value.sequence >= bound.trace_rows ||
        value.event_id !== "action-" + String(value.sequence).padStart(6, "0") ||
        value.category !== eventCategory(value.action_kind) || !hash(value.trace_row_sha256)) throw contractError();
    return value;
  }

  function checkedCatalog(value, bound, requestedOffset, requestedCategory) {
    checkedHeader(value, "saved_offline_run_event_catalog", bound);
    const cursor = value.page;
    if (value.trace_rows !== bound.trace_rows || value.event_count !== bound.trace_rows + 1 || !object(cursor) ||
        cursor.offset !== requestedOffset || cursor.limit !== pageSize || cursor.category !== requestedCategory ||
        !integer(cursor.matching_events) || cursor.matching_events > value.event_count || !Array.isArray(value.events) ||
        value.events.length > pageSize || cursor.returned !== value.events.length ||
        cursor.has_previous !== (requestedOffset > 0) ||
        cursor.has_next !== (requestedOffset + value.events.length < cursor.matching_events) ||
        value.events.length !== Math.min(pageSize, Math.max(0, cursor.matching_events - requestedOffset)) ||
        (requestedCategory === "all" && cursor.matching_events !== value.event_count)) throw contractError();
    const seen = new Set();
    let previous = -1;
    for (const event of value.events) {
      checkedEntry(event, bound);
      if (seen.has(event.event_id) || event.sequence <= previous ||
          (requestedCategory !== "all" && event.category !== requestedCategory)) throw contractError();
      seen.add(event.event_id); previous = event.sequence;
    }
    return value;
  }

  function checkedSide(value, bound, sequence, terminal) {
    if (!object(value) || value.boundary_sequence !== sequence ||
        !(value.observation === null || object(value.observation)) || !object(value.frame) ||
        value.observation_source !== (sequence === null ? null : terminal ? "summary_terminal" : "trace_row")) throw contractError();
    const frame = value.frame;
    const path = terminal ? "final.png" : "frames/" + String(sequence).padStart(6, "0") + ".png";
    if (sequence === null) {
      if (value.observation !== null || frame.available !== false || frame.reason !== "no_additional_action") throw contractError();
    } else if (frame.available === false) {
      if (frame.reason !== "not_saved" || bound.files.has(path)) throw contractError();
    } else {
      const saved = bound.files.get(path);
      if (frame.available !== true || frame.reason !== null || frame.path !== path || !saved ||
          !integer(frame.bytes) || frame.bytes < 1 || frame.bytes > maximumPngBytes || frame.bytes !== saved.bytes ||
          frame.sha256 !== saved.sha256 || !hash(frame.rgb_sha256) || frame.trace_pixels_matched !== (terminal ? null : true)) throw contractError();
    }
  }

  function checkedDetail(value, bound, requestedId, expected) {
    checkedHeader(value, "saved_offline_run_event_detail", bound);
    const event = checkedEntry(value.event, bound), terminal = event.event_type === "terminal";
    if (event.event_id !== requestedId || (expected && !sameEvent(event, expected))) throw contractError();
    checkedSide(value.before, bound, terminal ? null : event.sequence, false);
    checkedSide(value.after, bound, terminal ? event.sequence : event.sequence + 1,
      terminal || event.sequence + 1 === bound.trace_rows);
    const prior = terminal && bound.trace_rows ? "action-" + String(bound.trace_rows - 1).padStart(6, "0") : null;
    if (value.previous_action_event_id !== prior || (terminal && (!object(value.terminal) ||
        value.terminal.steps !== bound.trace_rows || value.execution !== null || value.raw_trace_row !== null)) ||
        (!terminal && (value.terminal !== null || value.stop_evidence !== null || !object(value.raw_trace_row) ||
          value.raw_trace_row.sequence !== event.sequence))) throw contractError();
    if (!terminal) {
      const row = value.raw_trace_row;
      for (const field of ["decision", "guard", "execution", "runtime"]) {
        if (!sameValue(value[field], row[field] ?? null)) throw contractError();
      }
      const decision = object(row.decision) ? row.decision : {}, execution = object(row.execution) ? row.execution : {};
      const action = object(decision.action) ? decision.action : {}, observation = object(row.observation) ? row.observation : null;
      if (!sameValue(value.before.observation, observation) ||
          event.action_kind !== (typeof action.kind === "string" ? action.kind : null) ||
          event.reason !== (typeof decision.reason === "string" ? decision.reason : null) ||
          event.visual_effect !== (typeof row.visual_effect === "string" ? row.visual_effect : null) ||
          event.execution_accepted !== (typeof execution.accepted === "boolean" ? execution.accepted : null) ||
          event.observation_sequence !== (integer(observation?.sequence) ? observation.sequence : null) ||
          event.observation_timestamp_ms !== (integer(observation?.timestamp_ms) ? observation.timestamp_ms : null)) throw contractError();
    }
    if (value.stop_evidence !== null) {
      const stop = value.stop_evidence, command = stop?.request, control = stop?.control;
      if (!terminal || !object(stop) || !object(command) || !object(control) || !hash(stop.request_sha256) ||
          !hash(stop.control_sha256) || stop.request_sha256 !== bound.files.get("stop-request.json")?.sha256 ||
          stop.control_sha256 !== bound.files.get("stop-control.json")?.sha256 ||
          command.schema_version !== 1 || command.kind !== "offline-run-stop-request" ||
          control.schema_version !== 1 || control.kind !== "offline-run-stop-control" || !hash(control.final_state_sha256) ||
          command.job_id !== bound.attempt_id || command.attempt_id !== bound.attempt_id ||
          control.job_id !== bound.attempt_id || control.attempt_id !== bound.attempt_id ||
          command.reason !== "operator_stop" || command.boundary_sequence !== bound.trace_rows ||
          control.boundary_sequence !== bound.trace_rows || command.timestamp_ms !== bound.trace_rows * 50 ||
          control.timestamp_ms !== command.timestamp_ms || control.request_sha256 !== stop.request_sha256 ||
          value.terminal.reason !== "operator_stop" || value.terminal.status !== "stopped") throw contractError();
    }
    return value;
  }

  function clearFrames() {
    for (const url of urls) URL.revokeObjectURL(url);
    urls.clear();
    for (const side of ["before", "after"]) {
      const picture = el("saved-event-" + side + "-image");
      picture.removeAttribute("src");
      for (const key of ["attemptId", "eventId", "sha256"]) delete picture.dataset[key];
      show(picture.id, false); show("saved-event-" + side + "-empty", true);
      text("saved-event-" + side + "-empty", "尚未选择事件");
      text("saved-event-" + side + "-meta", ""); text("saved-event-" + side + "-observation", "");
      text("saved-event-" + side + "-verification", "");
    }
  }

  function clearEvent() {
    eventRevision++; eventId = ""; eventDetail = null; clearFrames();
    show("saved-event-detail", false); text("saved-event-title", "选择一个已保存事件");
    text("saved-event-status", "选择一项查看对应的观察、决策和结果。");
    el("saved-event-decision").replaceChildren(); el("saved-event-execution").replaceChildren();
    text("saved-event-effect", ""); text("saved-event-raw", "");
    show("saved-event-terminal", false); show("saved-event-previous", false);
    el("saved-event-previous").disabled = true;
  }

  function reset() {
    generation++; listRevision++; source = null; targetRevision = -1; loading = false;
    page = null; offset = 0; category = "all"; clearEvent();
    el("saved-events-category").value = "all"; el("saved-events-list").replaceChildren();
    text("saved-events-source", ""); text("saved-events-page", "");
    text("saved-events-status", "选择已完成并保存原件的普通离线运行后，可查看事件。");
    controls();
  }

  function controls() {
    const ready = source !== null && current(context());
    el("saved-events-category").disabled = !ready || loading;
    el("saved-events-prev").disabled = !ready || loading || !page?.page.has_previous;
    el("saved-events-next").disabled = !ready || loading || !page?.page.has_next;
    el("saved-events-refresh").disabled = activeView !== "runs" || evidence !== "events" || !selected;
  }

  function actionText(value) {
    if (!object(value) || typeof value.kind !== "string") return "未记录（unknown）";
    const parts = [(actions[value.kind] || value.kind) + "（" + value.kind + "）"];
    if (value.skill && value.skill !== "basic") parts.push("技能 " + value.skill);
    if (value.target) parts.push("目标 " + value.target);
    if (value.direction === -1 || value.direction === 1) parts.push(value.direction === -1 ? "向左" : "向右");
    return parts.join(" · ");
  }

  function facts(id, values) {
    const list = el(id); list.replaceChildren();
    for (const [name, value] of values) {
      const term = document.createElement("dt"), description = document.createElement("dd");
      term.textContent = name; description.textContent = display(value); list.append(term, description);
    }
  }

  function renderList() {
    el("saved-events-list").replaceChildren();
    for (const event of page.events) {
      const button = document.createElement("button"), title = document.createElement("strong"), note = document.createElement("span");
      button.type = "button"; button.className = "saved-event-choice"; button.dataset.eventId = event.event_id;
      button.setAttribute("aria-pressed", String(eventId === event.event_id));
      title.textContent = event.event_type === "terminal" ? "终态 · 动作后边界 " + event.sequence :
        "动作 " + (event.sequence + 1) + " · " + categories[event.category];
      note.textContent = event.event_type === "terminal" ? display(event.reason) :
        "决策动作：" + (actions[event.action_kind] || display(event.action_kind)) + " · " + display(event.reason);
      button.append(title, note); button.addEventListener("click", () => { void selectEvent(event.event_id, event); });
      el("saved-events-list").append(button);
    }
  }

  async function readCatalog() {
    if (!source || !current(context())) return;
    const bound = context(), ticket = ++listRevision, at = offset, filter = category;
    loading = true; page = null; clearEvent(); el("saved-events-list").replaceChildren(); controls();
    text("saved-events-status", "正在读取这次运行的已保存事件…");
    text("saved-events-page", "");
    try {
      const query = new URLSearchParams({offset:String(at), limit:String(pageSize), category:filter});
      const value = await api("saved-run-evidence/" + bound.source.attempt_id + "/events?" + query);
      if (!current(bound) || ticket !== listRevision) return;
      page = checkedCatalog(value, bound.source, at, filter); loading = false;
      text("saved-events-status", "原记录 " + page.trace_rows + " 个动作 + 1 个终态 · " +
        categories[filter] + " " + page.page.matching_events + " 项。请选择一项查看。");
      text("saved-events-source", "原运行 " + source.attempt_id + " · 登记 " + source.registration_sha256.slice(0, 12));
      text("saved-events-page", page.events.length ? (at + 1) + "–" + (at + page.events.length) + " / " + page.page.matching_events : "此分类没有事件");
      renderList(); controls();
    } catch (error) {
      if (!current(bound) || ticket !== listRevision) return;
      page = null; loading = false; controls();
      text("saved-events-status", error.message || "原事件暂时无法读取，请刷新这次运行的记录。");
    }
  }

  function renderSide(side, value, terminal) {
    const prefix = "saved-event-" + side + "-", observation = value.observation;
    text(prefix + "title", terminal ? side === "before" ? "终态前：没有额外动作" : "运行终帧" : side === "before" ? "动作前" : "动作后");
    text(prefix + "meta", value.boundary_sequence === null ? "没有新增动作边界" : "动作边界 " + value.boundary_sequence +
      " · 原观察序号 " + display(observation?.sequence) + " · 原观察时间 " + display(observation?.timestamp_ms) + " ms");
    const observationParts = observation ? ["观察状态 " + display(observation.status), "地图 " + display(observation.map_id)] : ["原观察未保存"];
    for (const [key, name] of [["hp_ratio", "生命"], ["mp_ratio", "魔力"]]) {
      if (typeof observation?.[key] === "number") observationParts.push(name + " " + Math.round(observation[key] * 100) + "%");
    }
    if (Array.isArray(observation?.detections)) observationParts.push("检测对象 " + observation.detections.length + " 项");
    text(prefix + "observation", observationParts.join(" · "));
    const frame = value.frame;
    text(prefix + "empty", frame.available ? "正在核对原 PNG…" : frame.reason === "no_additional_action"
      ? "终态没有额外动作，也没有另存停止请求瞬间的画面。" : "这个动作边界未保存原画面（not_saved）。");
    text(prefix + "verification", frame.available ? frame.path === "final.png"
      ? "原运行 final.png；不是停止请求瞬间的截图。" : "原记录 " + frame.path
      : frame.reason === "not_saved" ? "保留缺失；不使用相邻画面。" : "可打开此前最后一个实际动作。");
  }

  function renderDetail(value) {
    const event = value.event, terminal = event.event_type === "terminal";
    show("saved-event-detail", true);
    text("saved-event-title", terminal ? "终态 · 已发生 " + event.sequence + " 个动作" : "动作 " + (event.sequence + 1) + " · " + categories[event.category]);
    text("saved-event-status", "已读取原事件 " + event.event_id + "。画面只显示该事件已保存的原件。");
    renderSide("before", value.before, terminal); renderSide("after", value.after, terminal);
    facts("saved-event-decision", [["决策动作", terminal ? "终态不增加动作" : actionText(value.decision?.action)],
      ["任务", value.decision?.task], ["决策状态", value.decision?.state], ["决策原因", value.decision?.reason],
      ["安全门", value.guard ? display(value.guard.state) + " · " + display(value.guard.reason) : null]]);
    const accepted = value.execution?.accepted;
    const executionFacts = [["实际模拟动作", terminal ? "没有额外派发" : actionText(value.execution?.applied_action)],
      ["模拟器接受", terminal ? "不适用" : accepted === true ? "是（针对实际模拟动作）" : accepted === false ? "否" : "未知（unknown）"],
      ["执行原因", value.execution?.reason], ["原执行事件", Array.isArray(value.execution?.events) ? value.execution.events.join("、") || "无" : null]];
    if (object(value.execution?.input_dispatch)) executionFacts.push(["输入映射收据", "原记录已保存；这是模拟输入映射，未据此宣称真实按键成功。"]);
    facts("saved-event-execution", executionFacts);
    text("saved-event-effect", terminal ? "终态没有新增动作的视觉效果。" : event.visual_effect === null || event.visual_effect === "unknown"
      ? "未知（unknown）：原记录没有足够依据确认动作效果。" : "原视觉效果：" + event.visual_effect);
    show("saved-event-terminal", terminal);
    if (terminal) {
      const stop = value.stop_evidence;
      facts("saved-event-terminal-facts", [["结果", label(value.terminal.status)], ["终态原因", value.terminal.reason],
        ["已发生动作", value.terminal.steps], ["累计模拟时间", display(value.terminal.simulated_seconds) + " s"],
        ...(stop ? [["原请求记录时间", stop.request.requested_at], ["停止控制边界", stop.control.boundary_sequence],
          ["边界模拟时间", stop.control.timestamp_ms + " ms（不是墙钟停止延迟）"],
          ["原运行时中断", value.runtime?.interruption?.reason]] : [])]);
      text("saved-event-terminal-note", stop ? "此终态来自原停止请求与控制记录。此前已发生的动作保留；请求瞬间没有另行截图。"
        : "此终态来自原运行结果，不增加动作，也不重跑模型或模拟器。");
    }
    show("saved-event-previous", !!value.previous_action_event_id);
    el("saved-event-previous").disabled = !value.previous_action_event_id;
    text("saved-event-raw", pretty(value));
  }

  async function readFrame(side, value, bound, ticket, selectedEvent) {
    if (!value.frame.available) return;
    const frame = value.frame, prefix = "saved-event-" + side + "-";
    const stillCurrent = () => current(bound) && ticket === eventRevision && eventId === selectedEvent;
    let url = "";
    try {
      const path = "/api/saved-run-evidence/" + bound.source.attempt_id + "/events/" + selectedEvent +
        "/frames/" + side + "?registration_sha256=" + bound.source.registration_sha256;
      const response = await fetch(path, {cache:"no-store", redirect:"error"});
      if (!stillCurrent()) return;
      if (!response.ok) throw new Error("原画面暂时不可用（HTTP " + response.status + "）。");
      const length = response.headers.get("content-length");
      if (length !== null && Number(length) !== frame.bytes) throw new Error("原 PNG 编码大小不符。");
      const bytes = new Uint8Array(await response.arrayBuffer());
      if (!stillCurrent()) return;
      if (bytes.byteLength !== frame.bytes || ![137,80,78,71,13,10,26,10].every((byte, index) => bytes[index] === byte)) throw new Error("原 PNG 编码大小或格式不符。");
      const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
      if (!stillCurrent()) return;
      const actual = [...digest].map(byte => byte.toString(16).padStart(2, "0")).join("");
      if (actual !== frame.sha256) throw new Error("原 PNG 的 SHA-256 不符。");
      url = URL.createObjectURL(new Blob([bytes], {type:"image/png"})); urls.add(url);
      const decoded = new Image();
      await new Promise((resolve, reject) => {
        decoded.onload = resolve; decoded.onerror = () => reject(new Error("原 PNG 无法显示。")); decoded.src = url;
      });
      if (!stillCurrent()) { URL.revokeObjectURL(url); urls.delete(url); return; }
      if (!decoded.naturalWidth || !decoded.naturalHeight || decoded.naturalWidth * decoded.naturalHeight > 4194304) throw new Error("原 PNG 像素大小不符。");
      const picture = el(prefix + "image"); picture.src = url;
      picture.dataset.attemptId = bound.source.attempt_id; picture.dataset.eventId = selectedEvent; picture.dataset.sha256 = actual;
      picture.alt = "运行 " + bound.source.attempt_id + " 事件 " + selectedEvent + (side === "before" ? " 前" : " 后") + "的原始保存画面";
      show(prefix + "image", true); show(prefix + "empty", false);
      text(prefix + "verification", (frame.path === "final.png" ? "原运行终帧 final.png" : "原记录 " + frame.path) +
        " · PNG 大小与摘要已核对" + (frame.trace_pixels_matched === true ? " · 服务端已核对原 trace 像素" : " · 不代表请求瞬间画面"));
    } catch (error) {
      if (url) { URL.revokeObjectURL(url); urls.delete(url); }
      if (!stillCurrent()) return;
      text(prefix + "empty", error.message || "原画面无法读取。");
      text(prefix + "verification", "未显示替代画面。请重新选择或刷新原事件。");
    }
  }

  async function selectEvent(id, expected = null) {
    if (!source || !current(context()) || loading ||
        !(id === "terminal" || (typeof id === "string" && /^action-[0-9]{6}$/.test(id) && Number(id.slice(7)) < source.trace_rows))) return;
    clearEvent(); eventId = id;
    const bound = context(), ticket = eventRevision;
    if (page) renderList();
    text("saved-event-status", "正在读取原事件 " + id + "…");
    try {
      const value = await api("saved-run-evidence/" + bound.source.attempt_id + "/events/" + id +
        "?registration_sha256=" + bound.source.registration_sha256);
      if (!current(bound) || ticket !== eventRevision || eventId !== id) return;
      eventDetail = checkedDetail(value, bound.source, id, expected); renderDetail(eventDetail);
      await Promise.all(["before", "after"].map(side => readFrame(side, eventDetail[side], bound, ticket, id)));
    } catch (error) {
      if (!current(bound) || ticket !== eventRevision || eventId !== id) return;
      clearEvent(); if (page) renderList();
      text("saved-event-status", error.message || "原事件暂时无法读取。");
    }
  }

  async function inspect(data) {
    if (activeView !== "runs" || evidence !== "events") { reset(); return; }
    if (!data || data.id !== selected || data.kind !== "run" || data.state !== "finished" || data.evidence_registration?.state !== "registered") {
      reset();
      text("saved-events-status", data?.kind !== "run" ? "事件查看仅支持普通离线运行。派生作业不会自动改为其来源任务。"
        : data.state !== "finished" ? "这次运行尚未完成；完成并保存原件后可查看事件。"
        : "这次运行的原件尚未成功登记，暂时不能查看事件。可刷新读取登记状态。");
      return;
    }
    let next;
    try { next = registration(data); }
    catch (error) { reset(); text("saved-events-status", error.message); return; }
    if (source && targetRevision === selectionRevision && source.attempt_id === next.attempt_id) {
      if (source.registration_sha256 !== next.registration_sha256 || !manifestMatches(source.source_manifest, next.source_manifest) ||
          source.trace_sha256 !== next.trace_sha256 || source.summary_sha256 !== next.summary_sha256 || source.trace_rows !== next.trace_rows) {
        reset(); text("saved-events-status", "这次运行的原件登记已改变，未合并另一份来源。请重新选择运行。");
      }
      return;
    }
    reset(); source = next; targetRevision = selectionRevision; await readCatalog();
  }

  bind("saved-events-category", "change", () => {
    const next = el("saved-events-category").value;
    if (!Object.hasOwn(categories, next)) return;
    category = next; offset = 0; return readCatalog();
  });
  bind("saved-events-prev", "click", () => { if (page?.page.has_previous) { offset = Math.max(0, offset - pageSize); return readCatalog(); } });
  bind("saved-events-next", "click", () => { if (page?.page.has_next) { offset += pageSize; return readCatalog(); } });
  bind("saved-events-refresh", "click", async () => {
    if (activeView !== "runs" || evidence !== "events" || !selected) return;
    reset();
    const id = selected, selection = selectionRevision, epoch = generation;
    const stillCurrent = () => activeView === "runs" && evidence === "events" && selected === id &&
      selectionRevision === selection && generation === epoch;
    // Gate the job response before app.js can update detail or construct a new event context.
    try { await loadJob(stillCurrent); }
    catch (error) {
      if (stillCurrent()) text("saved-events-status", "运行 " + id.slice(0, 8) + " 的原件状态读取失败：" +
        (error.message || "请重新刷新原记录。"));
    }
  });
  bind("saved-event-previous", "click", () => {
    const prior = eventDetail?.previous_action_event_id;
    if (prior) return selectEvent(prior, page?.events.find(event => event.event_id === prior) || null);
  });
  window.MapleSavedRunEvents = {inspect, reset, leave:reset, enter:() => {
    if (activeView === "runs" && evidence === "events") return inspect(detail);
  }};
  reset();
})();
