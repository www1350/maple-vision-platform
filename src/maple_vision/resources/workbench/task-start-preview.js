"use strict";
// A task preview grants no execution. Only the separate, explicit start saves an intent.
(() => {
  const idPattern = /^[0-9a-f]{32}$/, hashPattern = /^[0-9a-f]{64}$/;
  const isId = value => typeof value === "string" && idPattern.test(value);
  const isHash = value => typeof value === "string" && hashPattern.test(value);
  const clone = value => JSON.parse(JSON.stringify(value));
  const ordered = value => Array.isArray(value) ? value.map(ordered) : value && typeof value === "object" ?
    Object.fromEntries(Object.keys(value).sort().map(key => [key, ordered(value[key])])) : value;
  const canonical = value => JSON.stringify(ordered(value));
  const node = (tag, value, className) => {
    const item = document.createElement(tag);
    if (value !== undefined) item.textContent = String(value);
    if (className) item.className = className;
    return item;
  };
  const available = value => value === null || value === undefined ? "未提供" : String(value);
  const phaseNames = {fight:"战斗", collect:"拾取", talk:"对话", navigate:"导航", visit:"到访"};
  const endNames = {mission_complete:"任务目标完成", step_budget_exhausted:"模拟步数预算耗尽",
    supervisor_terminated:"监督器终止任务", execution_error:"执行发生异常", operator_stop:"明确请求停止"};
  const precheckNames = {accepted:"前置检查通过", rejected:"前置检查拒绝", unknown:"前置结果不确定"};
  const dispatchNames = {accepted:"已提交调度", not_attempted:"未发起调度", unknown:"调度结果不确定"};
  const conditionNames = {always:"无条件", loot_visible:"观察到可拾取物", no_loot_visible:"未观察到可拾取物"};
  const faultNames = {none:"正常运行", brief_dropout:"短时画面丢失", persistent_dropout:"持续画面丢失", duplicate_frames:"重复帧", freeze_input:"动作冻结"};
  let revision = 0, current = null, previewBusy = false, previewStamp = null, startBusy = false, pending = null;
  let historyRevision = 0, detailRevision = 0, historyLoaded = false, historyBusy = false;
  let historyRows = new Map(), knownBindings = new Map();
  const observedProjections = new Map();
  let inside = activeView === "runs";

  function readEditor() {
    const role = el("run-profile").value.trim() || null;
    const config = {kind:"run", job:el("class-select").value, map_id:el("map-select").value,
      model:el("model-select").value, mission:el("mission-select").value,
      seed:Number(el("seed").value), max_steps:Number(el("max-steps").value), fault:el("fault-select").value};
    const raw = {bindings:null, confirmation:null};
    const problems = [];
    if (role) {
      try {
        raw.bindings = localStorage.getItem("maple.keybindings.v1." + role);
        raw.confirmation = localStorage.getItem(keyConfirmationId(role));
        config.input_profile = storedKeyProfile(role);
        if (raw.confirmation === null) throw new Error("该角色缺少键位确认，请在角色键位页重新核对并保存。");
        config.input_confirmation = JSON.parse(raw.confirmation);
        if (!config.input_confirmation || typeof config.input_confirmation !== "object") {
          throw new Error("保存的键位确认无效，请重新核对并保存。");
        }
      } catch (error) { problems.push(error.message || "无法读取该角色的键位确认。"); }
    }
    const body = {config, role_label:role};
    return {body, problems, stamp:canonical({body, raw, kind:el("run-kind").value, catalog})};
  }

  function updateButtons() {
    if (el("run-kind").value === "run") {
      el("submit-run").disabled = !catalog || previewBusy || startBusy;
      text("submit-run", previewBusy ? "正在预览…" : "预览任务");
    }
    el("task-start-confirm").disabled = !inside || !current || previewBusy || startBusy || !!pending;
    show("task-start-confirm", !!current);
    el("task-start-reconcile").disabled = startBusy;
    show("task-start-reconcile", !!pending);
    el("task-start-refresh").disabled = historyBusy;
  }

  function invalidate(message = "配置或键位确认已变化，请重新预览任务。") {
    const wasVisible = !!current || previewBusy || !!pending;
    revision++;
    current = null;
    previewBusy = false;
    previewStamp = null;
    show("task-preview-content", false);
    show("task-preview-problems", false);
    if (wasVisible) text("task-preview-status", message);
    updateButtons();
  }

  function editorStillMatches(stamp) {
    try { return inside && activeView === "runs" && el("run-kind").value === "run" && readEditor().stamp === stamp; }
    catch { return false; }
  }

  function syncForm() {
    const stamp = current?.stamp || previewStamp;
    if (stamp && !editorStillMatches(stamp)) invalidate();
    updateButtons();
  }

  function appendFacts(parent, items) {
    const list = node("dl", undefined, "task-preview-facts");
    for (const [title, value] of items) list.append(node("dt", title), node("dd", value));
    parent.append(list);
  }

  function details(parent, title, data) {
    const box = node("details", undefined, "task-preview-technical");
    box.append(node("summary", title), node("pre", pretty(data), "json-view"));
    parent.append(box);
  }

  function section(parent, heading) {
    const box = node("section", undefined, "task-preview-section");
    box.append(node("h3", heading)); parent.append(box); return box;
  }

  function renderPreview(value, parent, hash) {
    parent.replaceChildren();
    const grid = node("div", undefined, "task-preview-grid"); parent.append(grid);
    const task = section(grid, "将执行什么");
    appendFacts(task, [["职业", label(value.selection.job)],
      ["职业版本", value.class_definition.version || "内置定义"],
      ["地图包", label(value.selection.map_id)],
      ["地图版本", value.map_definition.version || "内置定义"],
      ["入口地图", label(value.mission.entry_map)], ["任务", label(value.mission.id)]]);
    task.append(node("p", value.mission.conditional ? "按下列条件决定后续地图；各分支不一定都会经过。" : "按任务阶段执行。", "field-help"));
    const stages = node("ol", undefined, "task-preview-stages");
    for (const stage of value.mission.stages) {
      const item = node("li");
      item.append(node("strong", label(stage.map_id)));
      item.append(node("p", stage.phases.length ? stage.phases.map(p => phaseNames[p] || p).join(" → ") : "此阶段没有登记阶段动作。"));
      if (stage.navigation) {
        const navigationNames = {kind:"导航方式", target:"目标", target_platform:"目标平台", required_edge_kind:"必须经过", target_platform_id:"目标平台", platform_id:"平台", target_ladder:"目标梯子", ladder_id:"梯子", x:"横坐标", y:"纵坐标"};
        const navigation = Object.entries(stage.navigation).map(([key, item]) =>
          (navigationNames[key] || key) + "：" + (key === "required_edge_kind" && item === "ladder" ? "梯子" : item && typeof item === "object" ? JSON.stringify(item) : available(item))).join("；");
        item.append(node("p", navigation));
      }
      for (const transition of stage.transitions) item.append(node("p",
        "条件「" + (conditionNames[transition.condition] || transition.condition) + "」成立 → " + label(transition.target_map), "task-preview-branch"));
      stages.append(item);
    }
    task.append(stages);

    const conditions = section(grid, "本次条件");
    appendFacts(conditions, [["感知方式", label(value.parameters.model)],
      ["模型文件核验", value.parameters.model_file_qualification === "not_checked" ? "本次预览未核验模型文件" : available(value.parameters.model_file_qualification)],
      ["随机种子", value.parameters.seed], ["模拟步数上限", value.parameters.max_steps],
      ["故障样例", faultNames[value.parameters.fault] || value.parameters.fault],
      ["角色", value.input.role_label || "未选择角色"], ["预计用时", "未估算；步数不等于实际时长"]]);
    if (value.input.profile) {
      const bindings = node("ul", undefined, "task-preview-bindings");
      for (const binding of value.input.profile.bindings || []) bindings.append(node("li", binding.skill + " → " + binding.key));
      conditions.append(node("h4", "本次已确认键位"), bindings);
    } else conditions.append(node("p", "未采用角色键位确认。", "field-help"));
    const initial = value.initial_state;
    appendFacts(conditions, [["初始位置（样例设定）", label(initial.map_id) + " · X " + available(initial.x) + " / Y " + available(initial.y)],
      ["初始资源（样例设定）", "HP " + available(initial.hp) + " · MP " + available(initial.mp) + " · 弹药 " + available(initial.ammo)]]);
    conditions.append(node("p", "当前游戏资源未读取。此任务在项目离线样例中执行。", "field-help"));

    const end = section(parent, "何时结束");
    const list = node("ul", undefined, "task-preview-end");
    for (const condition of value.end_conditions) list.append(node("li", endNames[condition] || condition));
    end.append(list, node("p", value.cancellation?.running === true
      ? "排队时可取消。运行中可在执行证据中请求停止；当前操作结束并保存记录后才显示已停止。"
      : "这份预览声明：排队时可取消，不支持运行中手动取消。", "field-help"));
    details(parent, "查看配置与预览摘要", {preview_sha256:hash, preview:value});
  }

  function showProblems(problems) {
    el("task-preview-problems").replaceChildren(...problems.map(value => node("li", typeof value === "string" ? value : value.detail || value.code)));
    show("task-preview-problems", problems.length > 0);
  }

  async function preview() {
    if (previewBusy || startBusy || !inside || el("run-kind").value !== "run") return;
    invalidate();
    const generation = revision, editor = readEditor();
    show("task-preview", true);
    if (editor.problems.length) {
      text("task-preview-status", "请先处理以下问题，再预览任务。尚未提交开始请求。");
      showProblems(editor.problems); return;
    }
    previewBusy = true; previewStamp = editor.stamp; updateButtons();
    text("task-preview-status", "正在读取任务配置；此步骤不会启动任务。");
    try {
      const data = await api("task-preview", editor.body);
      if (generation !== revision) return;
      if (!editorStillMatches(editor.stamp)) { invalidate(); return; }
      if (data.schema_version !== 1 || data.scope !== "project_owned_synthetic_task_preview" ||
          data.read_only !== true || typeof data.ready !== "boolean") {
        throw new Error("任务预览的身份无效，请重新预览。");
      }
      if (!data.ready) {
        text("task-preview-status", "当前条件尚不能开始。此次仅预览，没有开始记录。");
        showProblems(data.problems || []); return;
      }
      if (!data.preview || !isHash(data.preview_sha256) || data.preview.kind !== "run") {
        throw new Error("任务预览缺少完整配置或摘要，请重新预览。");
      }
      renderPreview(data.preview, el("task-preview-content"), data.preview_sha256);
      current = {stamp:editor.stamp, body:clone(editor.body), hash:data.preview_sha256};
      text("task-preview-status", "请核对以下内容，确认后再开始离线任务。");
      show("task-preview-content", true);
      el("task-preview-heading").scrollIntoView?.({block:"start"});
    } catch (error) {
      if (generation === revision && editorStillMatches(editor.stamp)) {
        text("task-preview-status", "预览未完成，尚未开始任务。"); showProblems([error.message || String(error)]);
      }
    } finally {
      if (generation === revision) { previewBusy = false; previewStamp = null; }
      updateButtons();
    }
  }

  function hasRecordMetadata(value) {
    return typeof value.created_at === "string" && value.created_at.length <= 40 &&
      Number.isFinite(Date.parse(value.created_at)) && isHash(value.command_sha256) && isHash(value.expected_preview_sha256);
  }

  function checkedRecord(value, expectedId, command = null, summary = false) {
    if (!value || value.schema_version !== 1 || value.scope !== "project_owned_synthetic_start_history" ||
        value.read_only !== true || value.request_id !== expectedId || !isId(value.request_id) ||
        !["complete", "incomplete"].includes(value.record_state)) throw new Error("开始记录的身份不匹配，未采用该响应。");
    const complete = value.record_state === "complete";
    const validMetadata = hasRecordMetadata(value);
    if ((value.command_sha256 !== null && !isHash(value.command_sha256)) ||
        (value.expected_preview_sha256 !== null && !isHash(value.expected_preview_sha256))) {
      throw new Error("开始记录的身份摘要格式无效，未采用该响应。");
    }
    const validConfig = value.config !== null && typeof value.config === "object" && !Array.isArray(value.config);
    if (complete && (!validMetadata || (!summary && !validConfig))) throw new Error("完整开始记录缺少原命令或身份摘要。");
    if (command && ((value.expected_preview_sha256 !== null && value.expected_preview_sha256 !== command.expected_preview_sha256) ||
        (value.config !== null && canonical(value.config) !== canonical(command.config)) ||
        (validConfig && value.role_label !== command.role_label))) {
      throw new Error("开始记录与本次明确确认的内容不匹配，未采用该响应。");
    }
    const result = value.result, projection = value.projection;
    if (!projection || !["matched", "absent", "mismatch", "unavailable"].includes(projection.job_binding) ||
        (complete && !result) || (!complete && result !== null)) throw new Error("开始记录缺少可核验的结果。");
    if (result && (!Object.hasOwn(precheckNames, result.precheck) || !Object.hasOwn(dispatchNames, result.dispatch) ||
        (result.job_id !== null && !isId(result.job_id)))) throw new Error("开始记录的结果格式无效。");
    if (projection.job && (projection.job_binding !== "matched" || !isId(projection.job.id) ||
        !validMetadata || (!summary && !validConfig) ||
        (result?.job_id && projection.job.id !== result.job_id))) throw new Error("开始记录与实际任务身份不一致，未关联任务。");
    if (projection.job_binding === "matched" && !projection.job) throw new Error("开始记录没有对应的实际任务。");
    if (result?.precheck === "accepted" && (!isHash(result.preview_sha256) ||
        value.expected_preview_sha256 !== result.preview_sha256)) throw new Error("开始记录缺少一致的预览摘要。");
    if (result?.dispatch === "accepted" && (result.precheck !== "accepted" || result.code !== "submitted" || !result.job_id)) throw new Error("开始记录缺少一致的调度绑定。");
    return value;
  }

  function recordSummary(value) {
    if (!value.result) return "保存未完成；原结果不确定";
    return precheckNames[value.result.precheck] + " · " + dispatchNames[value.result.dispatch];
  }

  function actualJobText(value) {
    const job = value.projection.job;
    if (job && value.projection.job_binding === "matched") return job.id.slice(0, 8) + " · " + label(job.outcome || job.state);
    if (value.projection.job_binding === "mismatch") return "任务绑定不一致";
    if (value.projection.job_binding === "unavailable") return "暂时无法核对任务";
    if (value.result?.dispatch === "not_attempted" && !value.result.job_id) return "未创建任务";
    return "尚无可核验的任务";
  }

  function projectionReference(value) {
    const {config, ...reference} = value;
    reference.result = value.result ? {...value.result} : null;
    if (reference.result) delete reference.result.preview;
    return clone(reference);
  }

  function mergeKnownBinding(previous, value) {
    const facts = {request_id:value.request_id};
    for (const key of ["created_at", "command_sha256", "expected_preview_sha256", "role_label"]) {
      if ((value[key] !== null && value[key] !== undefined) ||
          (key === "role_label" && value[key] === null && hasRecordMetadata(value))) facts[key] = value[key];
    }
    if (value.result) facts.result = projectionReference(value).result;
    const job = value.result?.job_id || value.projection.job?.id;
    if (job) facts.job_id = job;
    const learned = {...previous};
    for (const [key, fact] of Object.entries(facts)) {
      if (Object.hasOwn(learned, key) && canonical(learned[key]) !== canonical(fact)) {
        throw new Error("开始记录与已读取的原命令或任务绑定不一致，未采用该响应。");
      }
      learned[key] = fact;
    }
    return learned;
  }

  function rememberBinding(bindings, value) {
    // Unknown observations may change the display, but never erase identity
    // facts. Reject overflow instead of evicting an identity still known here.
    if (!bindings.has(value.request_id) && bindings.size >= 128) {
      throw new Error("已读取的开始记录身份数量超出保存范围，未采用该响应。");
    }
    bindings.set(value.request_id, mergeKnownBinding(bindings.get(value.request_id), value));
  }

  function sameProjectionBinding(previous, value) {
    if (!hasRecordMetadata(previous) || !hasRecordMetadata(value)) return false;
    mergeKnownBinding(mergeKnownBinding(null, previous), value);
    // A completed original result is a new publication state. Only a catalog
    // read may update that state together with its result cell and inventory.
    return previous.record_state === value.record_state && !!previous.result === !!value.result;
  }

  function rememberProjection(value) {
    const previous = observedProjections.get(value.request_id), row = historyRows.get(value.request_id);
    const bindings = new Map(knownBindings);
    rememberBinding(bindings, value);
    const updateRow = row && sameProjectionBinding(row.record, value);
    knownBindings = bindings;
    // The binding limit also bounds these current projections. Neither cache
    // contains full previews/configs or has any authority to start jobs.
    observedProjections.set(value.request_id, {record:projectionReference(value), version:(previous?.version || 0) + 1});
    if (updateRow) {
      row.record = {...row.record, projection:clone(value.projection)};
      row.cell.textContent = actualJobText(row.record);
    }
  }

  function showRecord(value) {
    rememberProjection(value);
    detailRevision++;
    show("task-start-detail", true);
    text("task-start-detail-status", recordSummary(value));
    const content = el("task-start-detail-content"); content.replaceChildren();
    appendFacts(content, [["请求", value.request_id], ["创建时间", value.created_at ? new Date(value.created_at).toLocaleString("zh-CN") : "未完整保存"],
      ["结果说明", value.result?.detail || "结果记录尚未完整保存；查看历史不会重新提交。"],
      ["实际任务", actualJobText(value)]]);
    for (const problem of value.problems || []) content.append(node("p", problem.detail || problem.code, "field-help"));
    if (value.projection.job_binding === "matched" && value.projection.job) {
      const button = node("button", "查看此任务的执行证据", "button subtle"); button.type = "button";
      const identity = value.projection.job.id;
      button.addEventListener("click", () => chooseJob(identity).catch(fail)); content.append(button);
    }
    if (value.result?.preview) details(content, "查看当时保存的任务预览", value.result.preview);
    details(content, "查看原开始记录与当前任务状态", value);
  }

  async function readRecord(identity) {
    const generation = ++detailRevision;
    try {
      const value = checkedRecord(await api("task-starts/" + identity), identity);
      if (inside && generation === detailRevision) showRecord(value);
    } catch (error) {
      if (inside && generation === detailRevision) text("task-start-status", error.message || String(error));
    }
  }

  async function refreshHistory() {
    if (!inside || historyBusy) return;
    const generation = ++historyRevision;
    const observedAtStart = new Map([...observedProjections].map(([identity, item]) => [identity, item.version]));
    historyBusy = true; updateButtons();
    try {
      const data = await api("task-starts");
      if (!inside || generation !== historyRevision) return;
      if (data.schema_version !== 1 || data.scope !== "project_owned_synthetic_start_history" || data.read_only !== true || !Array.isArray(data.records)) {
        throw new Error("开始记录目录无效，请重新读取。");
      }
      const identities = new Set(), bindings = new Map(knownBindings);
      const rows = data.records.map(value => {
        checkedRecord(value, value.request_id, null, true);
        if (identities.has(value.request_id)) throw new Error("开始记录目录含有重复请求，未采用该响应。");
        identities.add(value.request_id);
        rememberBinding(bindings, value);
        const observed = observedProjections.get(value.request_id);
        if (observed && sameProjectionBinding(observed.record, value) && observed.version !== observedAtStart.get(value.request_id)) {
          // Only this request's newer observed projection wins over an older
          // in-flight list. A subsequently requested list keeps its own facts.
          return {...value, projection:clone(observed.record.projection)};
        }
        return value;
      });
      text("task-start-count", data.inventory.known_requests);
      const list = el("task-start-list"); list.replaceChildren();
      historyRows = new Map();
      for (const value of rows) {
        const row = node("tr"), time = node("td");
        row.dataset.requestId = value.request_id;
        time.append(node("span", value.created_at ? new Date(value.created_at).toLocaleString("zh-CN") : "时间未完整保存"), node("small", value.request_id.slice(0, 8), "job-id"));
        const choice = value.selection;
        const selection = choice ? [choice.job, choice.map_id, choice.mission].map(label).join(" · ") : "请求内容未完整保存";
        const resultCell = node("td", recordSummary(value));
        if (value.result?.detail) resultCell.append(node("small", value.result.detail, "task-start-reason"));
        const action = node("td"), button = node("button", "查看", "button subtle"); button.type = "button";
        button.addEventListener("click", () => readRecord(value.request_id)); action.append(button);
        const actual = node("td", actualJobText(value));
        row.append(time, node("td", selection), resultCell, actual, action); list.append(row);
        historyRows.set(value.request_id, {record:value, cell:actual});
      }
      show("task-start-table", rows.length > 0); historyLoaded = true;
      if (!pending) text("task-start-status", rows.length ? "完整记录 " + data.inventory.complete + " 条；未完成 " + data.inventory.incomplete + " 条。" : "尚无开始请求。");
      if (data.inventory.unknown_entries) el("task-start-status").append(node("span", " 另有 " + data.inventory.unknown_entries + " 项无法归属的存储条目，占用保存预算。"));
      knownBindings = bindings;
    } catch (error) {
      if (inside && generation === historyRevision) text("task-start-status", "开始记录读取失败：" + (error.message || String(error)));
    } finally {
      if (generation === historyRevision) historyBusy = false;
      updateButtons();
    }
  }

  async function start() {
    if (!current || startBusy || pending || !inside) return;
    const prepared = current;
    if (!editorStillMatches(prepared.stamp)) { invalidate(); return; }
    const command = {request_id:crypto.randomUUID().replaceAll("-", ""), expected_preview_sha256:prepared.hash,
      config:clone(prepared.body.config), role_label:prepared.body.role_label, confirmed:true};
    const generation = revision, selection = ++detailRevision;
    current = null; startBusy = true; pending = {command, stamp:prepared.stamp}; updateButtons();
    text("task-preview-status", "已明确开始，正在保存请求并检查当前条件。");
    text("task-start-status", "正在等待本次开始结果。请求 " + command.request_id.slice(0, 8));
    let received = false;
    try {
      const value = checkedRecord(await api("task-starts", command), command.request_id, command);
      received = true;
      pending = null;
      if (inside && generation === revision && editorStillMatches(prepared.stamp)) {
        text("task-preview-status", recordSummary(value) + "。" + (value.result?.detail || ""));
        if (selection === detailRevision) {
          showRecord(value);
          if (value.result?.dispatch === "accepted" && value.projection.job_binding === "matched" &&
              value.projection.job?.id === value.result.job_id) {
            await chooseJob(value.result.job_id); await refresh();
          }
        }
      }
      if (inside) await refreshHistory();
    } catch (error) {
      if (inside) {
        if (received) text("task-start-status", "开始结果已保存；请求 " + command.request_id.slice(0, 8) + " 的执行证据显示未刷新。可刷新记录后查看此请求。" + (error.message ? " " + error.message : ""));
        else {
          text("task-start-status", "尚未取得可核验的开始结果。请求 " + command.request_id.slice(0, 8) + "；请查询原请求，页面不会重发开始。" + (error.message ? " " + error.message : ""));
          if (generation === revision) text("task-preview-status", "开始结果不确定。请在开始记录中查询这次请求。");
        }
      }
    } finally { startBusy = false; updateButtons(); }
  }

  async function reconcile() {
    if (!pending || startBusy || !inside) return;
    const request = pending, generation = revision, selection = ++detailRevision; startBusy = true; updateButtons();
    try {
      const value = checkedRecord(await api("task-starts/" + request.command.request_id), request.command.request_id, request.command);
      if (pending === request) pending = null;
      if (inside) {
        const selectedCurrent = selection === detailRevision;
        if (selectedCurrent) { showRecord(value); text("task-start-status", "已读取原请求 " + request.command.request_id.slice(0, 8) + "；未再次提交开始。"); }
        if (generation === revision && !current && !previewBusy && editorStillMatches(request.stamp)) {
          text("task-preview-status", "已读取原开始请求 " + request.command.request_id.slice(0, 8) + "：" + recordSummary(value) + "。" + (value.result?.detail || "结果记录尚未完整保存，不会重新执行。"));
        }
        if (selectedCurrent) await refreshHistory();
      }
    } catch (error) {
      if (inside) text("task-start-status", error.status === 404
        ? "尚未找到原请求 " + request.command.request_id.slice(0, 8) + "，原请求仍可能在处理。未重新提交，请稍后再查询。"
        : "原请求 " + request.command.request_id.slice(0, 8) + " 仍未核实：" + (error.message || String(error)));
    } finally { startBusy = false; updateButtons(); }
  }

  function leave() {
    inside = false; historyRevision++; detailRevision++; historyBusy = false;
    observedProjections.clear();
    invalidate("已离开任务页面，请重新预览后再开始。");
  }
  function enter() {
    inside = true; updateButtons();
    if (!historyLoaded) refreshHistory();
  }

  el("run-form").addEventListener("input", () => invalidate());
  el("run-form").addEventListener("change", () => invalidate());
  el("task-start-confirm").addEventListener("click", () => start().catch(fail));
  el("task-start-refresh").addEventListener("click", () => refreshHistory());
  el("task-start-reconcile").addEventListener("click", () => reconcile());
  window.addEventListener("storage", event => {
    const role = el("run-profile").value.trim();
    if (!event.key || event.key === "maple.keybindings.v1." + role || event.key === keyConfirmationId(role)) invalidate();
  });
  window.addEventListener("pagehide", leave);
  window.MapleTaskStartPreview = Object.freeze({preview, invalidate, syncForm, leave, enter});
  updateButtons();
  if (inside) refreshHistory();
})();
