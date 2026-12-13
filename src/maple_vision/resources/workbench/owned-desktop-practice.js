"use strict";

(() => {
  const control = name => document.getElementById("owned-desktop-practice-" + name);
  if (!document.getElementById("view-owned-desktop-practice")) return;
  const base = "/api/owned-desktop-practice", scope = "project_owned_native_desktop_visual_loop";
  const states = new Set(["queued", "starting", "running", "stop_requested", "finalizing", "finished", "failed", "interrupted"]);
  const terminals = new Set(["finished", "failed", "interrupted"]);
  const stateNames = {queued:"已排队", starting:"正在打开练习窗口", running:"正在练习", stop_requested:"已请求停止",
    finalizing:"等待退出与保存", finished:"已结束", failed:"未能完成", interrupted:"已中断"};
  const effectNames = {SUCCESS:"画面变化已确认", LIKELY_SUCCESS:"画面变化可能符合预期", UNKNOWN:"画面效果尚未确认",
    FAILED:"画面效果未达到预期", TIMEOUT:"未在时限内确认画面效果"};
  const dispositions = {applied:"执行已确认", rejected:"执行被拒绝", unconfirmed:"执行结果尚未确认", not_dispatched:"未发送执行请求"};
  const observationReasons = {
    unknown_observation:"画面识别未通过。需要同时识别出唯一的角色、右上角地图标记、左上角生命条和魔法条。",
    stale_observation:"检查画面时，距开始采集已超过 250 毫秒。",
    ambiguous_player:"无法确认画面中只有一个角色。",
    unknown_resources:"未能同时读出生命值和魔法值。",
    player_dead:"画面显示角色的生命值为零。",
    clock_rollback:"本次检查的时钟读数早于上一次检查。",
    future_observation:"画面时间晚于本次检查时间。",
    duplicate_or_reordered_observation:"画面序号重复或顺序有误。",
    observation_timestamp_rollback:"画面时间早于上次确认的画面。"
  };
  const reasons = {
    cast_budget_reached:"已达到本次一次施放的上限，练习片段已保存。",
    move_budget_reached:"已达到本次移动上限。", capture_budget_reached:"已达到本次画面采集上限。",
    wall_deadline:"已达到本次执行时限。", duration_limit:"已达到本次执行时限。",
    manual_takeover:"本次练习已按停止请求结束。", manual_stop:"本次练习已按停止请求结束。",
    cancelled_before_start:"本次请求已在启动前取消，没有打开练习窗口或执行动作。",
    stopped_before_start:"本次请求已在启动前取消，没有打开练习窗口或执行动作。",
    focus_lost:"练习窗口已离开前台，本次练习已停止。",
    window_identity_changed:"练习窗口的身份或尺寸发生变化，本次练习已停止。",
    window_closed:"练习窗口已关闭。", window_missing:"练习窗口已不可用。",
    frame_stale:"画面超过本次允许的时限，本次练习已停止。",
    observation_unavailable:"本次画面无法支持继续执行，练习已停止。",
    execution_rejected:"执行请求未被接受，练习已停止。",
    acknowledgement_missing:"未能确认动作执行结果，练习已停止。",
    no_executable_intent:"本次没有可执行的动作请求。",
    service_closed:"工作台已请求停止本次练习。", service_closing:"工作台已请求停止本次练习。",
    service_restarted:"上次练习没有完整结束记录，不会自动恢复。",
    process_interrupted:"上次练习没有完整结束记录，不会自动恢复。",
    start_failed:"练习窗口启动或身份核对失败。请查看本次练习目录中的 failure-execution.json（如已保存）。",
    execution_failed:"练习执行失败。请查看本次练习目录中的 failure-execution.json（如已保存）。",
    seal_failed:"本次记录未能完整保存，已有现场已保留。",
    observed_directional_movement:"前后画面中观察到了对应方向的移动。",
    effect_not_yet_observed:"目前的画面不足以确认动作效果。",
    damage_requires_independent_visible_evidence:"目前的画面不足以确认施放效果。"
  };
  let catalog = null, known = false, readError = "", actionError = "";
  let catalogRevision = 0, catalogReader = null, pollTimer = null;
  let selectedId = "", selectionRevision = 0, historySignature = "";
  let review = null, reviewRevision = 0, reviewReader = null, reviewAttemptId = "", reviewMessage = "";
  let stepIndex = 0, framePair = null, playing = false, playbackTimer = null;
  let startAttempt = null, stopAttempt = null;
  let feedbackAttempt = null, feedbackMessage = "";
  const stopAcknowledged = new Set();

  const inView = () => location.hash === "#owned-desktop-practice";
  const isId = value => typeof value === "string" && /^[A-Za-z0-9_-]{1,100}$/.test(value);
  const isText = value => typeof value === "string" && value.length <= 300;
  const isReason = value => value === null || isText(value);
  const sequence = value => Number.isSafeInteger(value) && value >= 0 && value < 60;
  const timeString = value => typeof value === "string" && /^(0|[1-9][0-9]{0,29})$/.test(value);
  const sessionPath = id => "/sessions/" + encodeURIComponent(id);
  const active = () => catalog?.sessions.find(item => item.id === catalog.active_id) ||
    catalog?.sessions.find(item => !item.terminal) || null;
  const selected = () => catalog?.sessions.find(item => item.id === selectedId) || null;
  const atCapacity = () => catalog && catalog.sessions.length + catalog.unknown_entries >= catalog.limits.max_jobs;
  const setText = (name, value) => {
    const node = control(name), next = String(value);
    if (node.textContent !== next) node.textContent = next;
  };
  const visible = (name, value) => control(name).classList.toggle("hidden", !value);
  const dateLabel = value => {
    if (value === null) return "创建时间未记录";
    const date = new Date(value);
    return Number.isNaN(date.valueOf()) ? "创建时间未记录" : date.toLocaleString("zh-CN", {hour12:false});
  };
  const countsKeys = ["move", "cast", "frames", "unconfirmed", "capture_attempts"];
  function validCounts(value) {
    return value && countsKeys.every(key => Number.isSafeInteger(value[key]) && value[key] >= 0) &&
      value.move <= 40 && value.cast <= 1 && value.frames <= 60 && value.capture_attempts <= 60 &&
      value.frames <= value.capture_attempts && value.unconfirmed <= 41;
  }
  function validDetail(value) {
    return value && isId(value.id) && value.scope === scope && states.has(value.state) &&
      value.terminal === terminals.has(value.state) && (value.created_at === null || isText(value.created_at)) &&
      typeof value.stop_requested === "boolean" && isReason(value.reason) &&
      (value.counts === null || (value.terminal && validCounts(value.counts))) &&
      typeof value.verified === "boolean" && typeof value.review_available === "boolean" &&
      (!value.review_available || (value.terminal && value.verified && value.counts !== null)) &&
      isReason(value.result_status) && value.real_client_result === false && value.ready_for_user_acceptance === false;
  }
  function validCatalog(value) {
    return value && value.scope === scope && typeof value.available === "boolean" && typeof value.closing === "boolean" &&
      value.limits?.max_jobs === 8 && Array.isArray(value.sessions) && value.sessions.length <= 16 &&
      Number.isSafeInteger(value.unknown_entries) && value.unknown_entries >= 0 &&
      value.sessions.every(validDetail) && new Set(value.sessions.map(item => item.id)).size === value.sessions.length &&
      value.sessions.filter(item => !item.terminal).length <= 1 &&
      (value.active_id === null || (isId(value.active_id) && value.sessions.some(item => item.id === value.active_id)));
  }
  function validReview(value, item) {
    if (!value || value.schema_version !== 1 || value.scope !== scope || value.id !== item.id || !isId(value.run_id) ||
      value.result_status !== item.result_status || value.reason !== item.reason || !validCounts(value.counts) ||
      !countsKeys.every(key => value.counts[key] === item.counts[key]) || typeof value.execution_prefix_verified !== "boolean" ||
      !Array.isArray(value.cast_effect_statuses) || value.cast_effect_statuses.some(status => !Object.hasOwn(effectNames, status)) ||
      !Array.isArray(value.frames) || value.frames.length !== value.counts.frames || !Array.isArray(value.steps) || value.steps.length > 60) return false;
    const frameIds = new Set();
    for (const frame of value.frames) {
      if (!frame || !sequence(frame.sequence) || frameIds.has(frame.sequence) || frame.width !== 320 || frame.height !== 192 ||
        typeof frame.png_sha256 !== "string" || !/^[a-f0-9]{64}$/.test(frame.png_sha256) ||
        !timeString(frame.capture_started_ns) || !timeString(frame.captured_monotonic_ns) ||
        BigInt(frame.captured_monotonic_ns) < BigInt(frame.capture_started_ns)) return false;
      frameIds.add(frame.sequence);
    }
    return value.steps.every((step, index) => step && sequence(step.sequence) &&
      (index === 0 || step.sequence > value.steps[index - 1].sequence) && ["move", "cast", null].includes(step.action_kind) &&
      [-1, 0, 1, null].includes(step.direction) && ["basic", "lucky_seven", null].includes(step.skill) &&
      Object.hasOwn(dispositions, step.disposition) && isReason(step.reason) &&
      (step.visual_effect_status === null || Object.hasOwn(effectNames, step.visual_effect_status)) &&
      (step.before_frame === null || frameIds.has(step.before_frame)) &&
      (step.after_frame === null || (frameIds.has(step.after_frame) &&
        (step.before_frame === null || step.after_frame > step.before_frame))));
  }
  async function request(path, body, controller = new AbortController()) {
    const timeout = setTimeout(() => controller.abort(), 10000);
    try {
      const response = await fetch(base + path, {method:body === undefined ? "GET" : "POST", credentials:"same-origin", cache:"no-store",
        ...(body === undefined ? {} : {headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)}), signal:controller.signal});
      if (!response.ok) {
        const error = new Error("练习请求未完成"); error.status = response.status; throw error;
      }
      return await response.json();
    } finally { clearTimeout(timeout); }
  }
  function observationReason(step) {
    if (review?.reason !== "observation_unavailable" || step?.disposition !== "not_dispatched" ||
        step.action_kind !== null || step.before_frame === null || step.after_frame !== null ||
        step.visual_effect_status !== null || !Object.hasOwn(observationReasons, step.reason)) return "";
    return observationReasons[step.reason];
  }
  function reasonLabel(item) {
    if (review?.id === item.id && review.reason === item.reason) {
      const reason = observationReason(review.steps.at(-1));
      if (reason) return reason + "练习已停止。";
    }
    if (Object.hasOwn(reasons, item.reason)) return reasons[item.reason];
    return item.state === "interrupted" ? "上次练习没有完整结束记录，现场已保留，不会自动恢复。" :
      item.state === "failed" ? "本次练习未能完成，已有现场已保留。" :
      item.result_status === "prefix_saved" ? "本次有界练习片段已保存。" : "本次练习已结束。";
  }
  function actionLabel(step) {
    if (step.action_kind === "move") return step.direction === 1 ? "向右移动" : step.direction === -1 ? "向左移动" : "移动请求";
    if (step.action_kind === "cast") return step.skill === "lucky_seven" ? "施放双飞斩" : step.skill === "basic" ? "施放基础技能" : "施放请求";
    if (observationReason(step)) return "检查画面时停止，未生成动作请求";
    return "没有可执行动作请求";
  }
  function renderControls() {
    const item = active();
    control("start").disabled = Boolean(!known || !catalog?.available || catalog.closing || atCapacity() || item || startAttempt || stopAttempt);
    control("stop").disabled = Boolean(!item || item.terminal || item.stop_requested || item.state === "finalizing" ||
      stopAttempt || stopAcknowledged.has(item.id));
    control("refresh").disabled = Boolean(catalogReader);
    setText("start", startAttempt ? startAttempt.inFlight ? "正在提交开始请求…" : "开始结果待确认" : "开始自有窗口练习");
    setText("stop", stopAttempt ? "正在提交停止请求…" : item && (item.stop_requested || item.state === "finalizing" || stopAcknowledged.has(item.id)) ?
      "等待实际退出与保存" : "请求停止当前练习");
  }
  function renderCurrent() {
    const item = active();
    const unavailable = catalog && (!catalog.available || catalog.closing || atCapacity());
    let name = item ? stateNames[item.state] : known ? "当前未在运行" : "状态未确认";
    let message = item ? item.state === "queued" ? "开始请求已经保存，正在等待启动练习窗口。计数将在实际结束后确认。" :
      item.state === "starting" ? "正在打开自己的练习窗口。窗口打开后请保持其在前台。" :
      item.state === "running" ? "正在读取练习窗口画面并执行有界动作。计数将在实际结束后确认。" :
      "正在等待执行返回、实际退出与保存，尚不能确认本次练习已经结束。" :
      unavailable ? "当前不能开始新的自有窗口练习。已有记录仍可在下方查看。" :
      "可以明确开始一次新的自有窗口练习，也可以在下方选择已有记录。";
    if (item?.terminal) { name = "等待作业释放"; message = "结束记录已保存，正在等待作业释放。已有结果可在下方查看。"; }
    if (item && (stopAttempt?.id === item.id || stopAcknowledged.has(item.id) || item.stop_requested)) {
      name = "等待实际退出与保存"; message = "已请求停止。停止请求不是结束记录，请等待实际退出与保存完成。";
    }
    if (!known) { name = item ? "上次读取：" + name : "状态未确认"; message = "尚未取得最新状态。请重新读取；不会自动开始或重复练习。"; }
    if (startAttempt && !item) {
      name = "开始结果待确认";
      message = "正在通过状态清单核对开始结果。即使开始响应尚未返回，查到当前练习后也可请求停止；不会自动重发开始请求。";
    }
    setText("state", name); control("state").className = "badge" + (item && !item.terminal ? " running" : "");
    setText("status", message);
    visible("availability", Boolean(unavailable));
    if (unavailable) setText("availability", catalog.closing ? "工作台正在关闭，不能开始新的练习；请等待现有练习退出。" :
      atCapacity() ? "练习记录与未完成残留已达到 8 次保存上限。已有结果仍可查看，失败和未完成记录也会保留。" :
      "当前环境无法打开自有练习窗口，需要 Windows 环境。已有记录仍可回看。");
    const errors = [actionError, readError].filter(Boolean);
    setText("error", errors.join("\n")); visible("error", errors.length > 0);
  }
  function renderHistory() {
    if (!catalog) return;
    const signature = JSON.stringify([catalog.sessions, selectedId]);
    if (signature === historySignature) return;
    historySignature = signature;
    setText("history-count", catalog.sessions.length); visible("history-empty", catalog.sessions.length === 0);
    setText("history-empty", "尚无练习记录。明确开始后，记录会保留在这里。");
    control("history").replaceChildren(...catalog.sessions.map(item => {
      const button = document.createElement("button"), title = document.createElement("strong");
      const time = document.createElement("time"), note = document.createElement("small");
      button.type = "button"; button.className = "owned-practice-history-item";
      button.setAttribute("data-session-id", item.id); button.setAttribute("aria-current", String(item.id === selectedId));
      title.textContent = "自有窗口练习 · " + stateNames[item.state];
      time.textContent = dateLabel(item.created_at);
      if (item.created_at !== null) time.setAttribute("datetime", item.created_at);
      note.textContent = item.counts ? "移动 " + item.counts.move + " 次 · 施放 " + item.counts.cast + " 次 · " + item.counts.frames + " 帧" : "最终计数尚未确认";
      button.append(title, time, note); button.addEventListener("click", () => selectSession(item.id)); return button;
    }));
  }
  function renderSelected() {
    const item = selected();
    visible("detail", Boolean(item));
    control("feedback").disabled = !inView() || !known || !item?.review_available || !review || Boolean(feedbackAttempt);
    setText("feedback-status", feedbackMessage);
    if (!item) return;
    setText("detail-state", stateNames[item.state]); setText("created", "创建于 " + dateLabel(item.created_at));
    setText("result", item.terminal ? reasonLabel(item) : "本次练习尚未确认结束，最终计数和回看将在实际退出与保存后提供。");
    for (const key of countsKeys) setText(key.replaceAll("_", "-"), item.counts === null ? "待确认" : item.counts[key]);
    setText("review-status", reviewMessage || (item.review_available ? "正在读取保存的回看记录…" :
      item.terminal ? "本次暂无完整且通过校验的回看记录，已有现场会保留。" : "练习尚未结束，请等待退出与保存完成。"));
    visible("review", Boolean(review));
  }
  function render() { renderControls(); renderCurrent(); renderHistory(); renderSelected(); }
  function cancelCatalog() {
    catalogRevision++; catalogReader?.abort(); catalogReader = null;
    clearTimeout(pollTimer); pollTimer = null;
  }
  function clearReview() {
    pausePlayback(); framePair = null;
    reviewRevision++; reviewReader?.abort(); reviewReader = null;
    review = null; reviewAttemptId = ""; reviewMessage = ""; stepIndex = 0;
    visible("review", false); visible("step-detail", false); visible("player", false);
    visible("jump-cast", false); visible("mp", false); setText("mp", "");
    for (const name of ["jump-cast", "play", "first"]) control(name).disabled = true;
    control("step").replaceChildren(); control("step").disabled = true;
    control("step-prev").disabled = true; control("step-next").disabled = true;
    for (const side of ["before", "after"]) control(side + "-frame").replaceChildren();
  }
  function selectSession(id) {
    if (!isId(id) || !catalog?.sessions.some(item => item.id === id) || !inView()) return;
    selectionRevision++; selectedId = id; feedbackMessage = ""; clearReview(); render(); ensureReview();
  }
  function schedulePoll(delay) {
    clearTimeout(pollTimer);
    if (inView()) pollTimer = setTimeout(readCatalog, delay ?? (active() || startAttempt || stopAttempt ? 500 : 2000));
  }
  function reconcileStart() {
    if (!startAttempt) return;
    const attempt = startAttempt;
    const created = catalog.sessions.filter(item => !attempt.beforeIds.has(item.id));
    const item = catalog.sessions.find(entry => entry.id === attempt.acceptedId) ||
      created.find(entry => entry.id === catalog.active_id) || (created.length === 1 ? created[0] : null);
    if (!item) return;
    attempt.acceptedId = item.id;
    if (selectedId !== item.id && selectionRevision === attempt.selectionRevision) selectSession(item.id);
    if (!attempt.inFlight) { startAttempt = null; actionError = ""; }
  }
  async function readCatalog() {
    if (!inView() || catalogReader) return;
    const serial = ++catalogRevision, controller = new AbortController(); catalogReader = controller; renderControls();
    try {
      const data = await request("", undefined, controller);
      if (serial !== catalogRevision || !inView()) return;
      if (!validCatalog(data)) throw new Error("练习状态无效");
      catalog = data; known = true; readError = "";
      reconcileStart();
      if (!selectedId && data.sessions.length) selectSession(active()?.id || data.sessions[0].id);
      if (!selected()?.review_available || (review && !validReview(review, selected()))) clearReview();
      render(); ensureReview();
    } catch {
      if (serial !== catalogRevision || !inView()) return;
      known = false; readError = "未能读取最新练习状态。请检查工作台连接，再点击“重新读取状态”。"; render();
    } finally {
      if (serial === catalogRevision) { catalogReader = null; renderControls(); schedulePoll(); }
    }
  }
  function acceptMutation(data) {
    if (!validDetail(data)) throw new Error("练习状态无效");
    const existing = catalog.sessions.find(item => item.id === data.id);
    // A delayed acknowledgement cannot replace a newer terminal or stopping catalog row.
    if (!existing || (!existing.terminal && (data.terminal || (!existing.stop_requested && data.stop_requested)))) {
      catalog.sessions = [data, ...catalog.sessions.filter(item => item.id !== data.id)];
    }
    const stored = catalog.sessions.find(item => item.id === data.id);
    if (!stored.terminal && !catalog.active_id) catalog.active_id = stored.id;
  }
  async function ensureReview() {
    const item = selected();
    if (!inView() || !item?.review_available || reviewAttemptId === item.id || reviewReader) return;
    const id = item.id, serial = ++reviewRevision, controller = new AbortController();
    reviewAttemptId = id; reviewReader = controller; reviewMessage = "正在读取保存的回看记录…"; renderSelected();
    try {
      const data = await request(sessionPath(id) + "/review", undefined, controller);
      if (serial !== reviewRevision || selectedId !== id || !inView()) return;
      if (!validReview(data, item)) throw new Error("回看记录无效");
      review = data; reviewMessage = data.execution_prefix_verified ? "已读取通过核验的保存记录。回看只读取原始帧，不会再次执行动作。" :
        "已读取保存记录；本次执行片段尚未完整核验。";
      const statuses = [...new Set(data.cast_effect_statuses)];
      setText("cast-effect", statuses.length ? "施放：" + statuses.map(status => effectNames[status]).join("；") : "本次没有已保存的施放画面结论。");
      control("step").replaceChildren(...data.steps.map((step, index) => new Option("第 " + (step.sequence + 1) + " 步 · " + actionLabel(step), String(index))));
      stepIndex = 0; control("step").value = "0"; renderSelected(); renderStep();
    } catch {
      if (serial !== reviewRevision || selectedId !== id || !inView()) return;
      review = null; reviewMessage = "未能读取完整且匹配的回看记录。请重新读取状态；不会替换画面或重新执行练习。"; renderSelected();
    } finally { if (serial === reviewRevision) reviewReader = null; }
  }
  // Use the selected step's two exact, already loaded PNGs. The owned
  // scene.py fixture paints a 100 x 5 bar. Reject gradients, gaps, scaling,
  // transparent pixels or an inconsistent row. Never modify saved effects.
  function mpLength(image) {
    if (image.naturalWidth !== 320 || image.naturalHeight !== 192) return null;
    const canvas = document.createElement("canvas");
    canvas.width = 320; canvas.height = 192;
    const ctx = canvas.getContext("2d");
    if (!ctx) return null;
    ctx.drawImage(image, 0, 0);
    const rgb = ctx.getImageData(0, 0, 320, 27).data;
    const same = (x, y, r, g, b) => {
      const p = (320 * y + x) * 4;
      return rgb[p] === r && rgb[p + 1] === g && rgb[p + 2] === b && rgb[p + 3] === 255;
    };
    if (!same(3, 3, 17, 23, 36) || !same(115, 26, 17, 23, 36)) return null;
    let length = 0;
    while (length < 100 && same(8 + length, 15, 80, 140, 255)) length++;
    for (let y = 15; y < 20; y++) {
      for (let x = 8; x < 108; x++) {
        if (x < 8 + length ? !same(x, y, 80, 140, 255) : !same(x, y, 35, 42, 60)) return null;
      }
    }
    return length;
  }
  function castIndex() {
    if (review?.counts.cast !== 1) return -1;
    return review.steps.findIndex(step => step.action_kind === "cast" && step.disposition === "applied");
  }
  function showBarChange(pair) {
    if (castIndex() !== stepIndex) return;
    try {
      const before = mpLength(pair.before), after = mpLength(pair.after);
      if (before === null || after === null) return;
      setText("mp", "原帧中的魔法条长度 " + before + "% → " + after + "%。仅凭魔法条无法判断命中或伤害。");
      visible("mp", true);
    } catch {
      // Canvas readback may be unavailable. Keep the original frames and verdict.
    }
  }
  function pausePlayback(message = "") {
    clearTimeout(playbackTimer); playbackTimer = null; playing = false;
    const last = review && stepIndex === review.steps.length - 1;
    setText("play", last ? "从头播放" : "慢速播放");
    setText("playback", message);
  }
  function isCurrent(pair) {
    return framePair === pair && pair.id === selectedId && inView();
  }
  function scheduleStep(pair) {
    if (!playing || !isCurrent(pair)) return;
    if (pair.failed) { pausePlayback("本步画面不完整，已暂停。可手动切换步骤。"); return; }
    if (!pair.before || !pair.after) {
      setText("playback", "正在读取本步的两张原图…"); return;
    }
    if (stepIndex + 1 >= review.steps.length) { pausePlayback("播放结束，已停在最后一步。"); return; }
    setText("playback", "正在播放已保存画面，每步停留 1.2 秒。");
    clearTimeout(playbackTimer);
    playbackTimer = setTimeout(() => {
      if (!playing || !isCurrent(pair)) return;
      stepIndex++; renderStep();
    }, 1200);
  }
  function renderFrame(side, number, pair) {
    const area = control(side + "-frame"), note = document.createElement("p");
    area.replaceChildren(note);
    if (number === null) {
      pair.failed = true;
      if (side === "after" && observationReason(review.steps[stepIndex])) {
        setText("after-caption", "没有动作后画面"); note.textContent = "这一步没有发送动作，只保存了动作前的画面。"; return;
      }
      setText(side + "-caption", "没有保存的新帧"); note.textContent = "本步骤没有对应的保存画面。"; return;
    }
    setText(side + "-caption", "保存帧 " + number); note.textContent = "正在读取这张保存画面…";
    const image = document.createElement("img"); image.alt = "第 " + (review.steps[stepIndex].sequence + 1) + " 步的动作" + (side === "before" ? "前" : "后") + "保存画面，帧 " + number;
    image.width = 320; image.height = 192;
    function failed(message) {
      if (!isCurrent(pair)) return;
      pair.failed = true; note.textContent = message;
      scheduleStep(pair);
    }
    image.addEventListener("load", () => {
      if (!isCurrent(pair)) return;
      if (image.naturalWidth !== 320 || image.naturalHeight !== 192) {
        failed("保存画面的尺寸不匹配，未显示。"); return;
      }
      area.replaceChildren(image); pair[side] = image;
      if (pair.before && pair.after && !pair.failed) showBarChange(pair);
      scheduleStep(pair);
    });
    image.addEventListener("error", () => failed("这张原始画面缺失或未通过读取校验，没有替代画面。"));
    // The session and exact sequence, never a response-supplied URL or path, choose the image.
    image.src = base + sessionPath(pair.id) + "/frames/" + number;
  }
  function renderStep() {
    const step = review?.steps[stepIndex];
    visible("player", Boolean(step));
    control("step").disabled = !review?.steps.length;
    control("step-prev").disabled = !step || stepIndex === 0;
    control("step-next").disabled = !step || stepIndex + 1 >= review.steps.length;
    visible("steps-empty", Boolean(review && !review.steps.length)); visible("step-detail", Boolean(step));
    if (!step) return;
    control("step").value = String(stepIndex);
    control("first").disabled = stepIndex === 0;
    control("play").disabled = review.steps.length < 2;
    setText("position", "第 " + (stepIndex + 1) + " / " + review.steps.length + " 步");
    const cast = castIndex();
    visible("jump-cast", cast >= 0); control("jump-cast").disabled = cast < 0;
    if (cast >= 0) {
      const target = review.steps[cast];
      setText("jump-cast", "查看施放 · 第 " + (target.sequence + 1) + " 步" + (target.skill === "lucky_seven" ? " 双飞斩" : ""));
    }
    if (!playing) pausePlayback(review.steps.length > 1 ? "慢速播放只切换保存的画面，不会再次执行动作。" : "只保存了这一步。");
    visible("mp", false); setText("mp", "");
    const pair = framePair = {id:selectedId, before:null, after:null, failed:false};
    setText("intent", actionLabel(step)); setText("execution", dispositions[step.disposition]);
    setText("effect", step.visual_effect_status === null ? "没有保存的画面结论" : effectNames[step.visual_effect_status]);
    const fallback = step.disposition === "applied" ? "执行确认仅记录动作执行情况，画面效果需单独判断。" : "本步骤未获得完整的执行与画面确认。";
    setText("step-reason", observationReason(step) || (Object.hasOwn(reasons, step.reason) ? reasons[step.reason] : fallback));
    renderFrame("before", step.before_frame, pair); renderFrame("after", step.after_frame, pair);
    scheduleStep(pair);
  }
  control("start").addEventListener("click", async () => {
    if (control("start").disabled || !inView()) return;
    if (playing) pausePlayback("已暂停回看。");
    cancelCatalog(); actionError = "";
    const attempt = {inFlight:true, acceptedId:null, beforeIds:new Set(catalog.sessions.map(item => item.id)), selectionRevision};
    startAttempt = attempt; render(); schedulePoll(0);
    try {
      const data = await request("/start", {});
      if (startAttempt !== attempt) return;
      acceptMutation(data); attempt.acceptedId = data.id;
    } catch (error) {
      if (startAttempt !== attempt) return;
      known = false;
      actionError = error.status === 409 || error.status === 422 || error.status === 503 ?
        "本次开始请求未被接受。正在读取当前状态，请核对已有练习或保存限额。" :
        "开始响应尚未确认。正在通过状态清单核对；不会自动重复请求。";
      if ([409, 422, 503].includes(error.status) && !attempt.acceptedId) startAttempt = null;
    } finally {
      attempt.inFlight = false;
      if (startAttempt === attempt) reconcileStart();
      cancelCatalog(); render(); schedulePoll(0);
    }
  });
  control("stop").addEventListener("click", async () => {
    const item = active();
    if (control("stop").disabled || !item || !inView()) return;
    const attempt = {id:item.id}; stopAttempt = attempt; actionError = ""; cancelCatalog(); render(); schedulePoll(0);
    try {
      const data = await request(sessionPath(attempt.id) + "/stop", {});
      if (data.id !== attempt.id) throw new Error("停止结果不匹配");
      acceptMutation(data);
      if (!data.terminal && !data.stop_requested && data.state !== "finalizing") throw new Error("停止尚未确认");
      stopAcknowledged.add(attempt.id);
    } catch {
      actionError = "停止响应尚未确认，不能据此认定练习已结束。请读取当前状态；必要时可再次明确请求停止。";
    } finally {
      if (stopAttempt === attempt) stopAttempt = null;
      cancelCatalog(); render(); schedulePoll(0);
    }
  });
  function manualRefresh() {
    if (!inView()) return;
    readError = ""; actionError = ""; clearReview(); cancelCatalog(); render(); readCatalog();
  }
  control("feedback").addEventListener("click", async () => {
    const item = selected(), captured = review;
    if (control("feedback").disabled || !item || !captured || feedbackAttempt) return;
    const attempt = {id:item.id, runId:captured.run_id, selection:selectionRevision};
    feedbackAttempt = attempt; feedbackMessage = "正在核对这次已结束练习的原帧与记录…"; render();
    const current = () => inView() && selectedId === attempt.id && selectionRevision === attempt.selection && review === captured;
    try {
      const response = await request(sessionPath(attempt.id) + "/feedback/prepare", {
        expected_run_id:attempt.runId, confirmed:true
      });
      if (!current()) return;
      if (response?.id !== attempt.id || response.owned_desktop?.run_id !== attempt.runId ||
          response.owned_desktop?.scope !== scope || !/^[0-9a-f]{64}$/.test(response.owned_desktop?.projection_sha256 || "") ||
          response.real_client_result !== false || response.ready_for_user_acceptance !== false ||
          !Array.isArray(response.default_selections) || response.default_selections.length) {
        throw new Error("feedback identity mismatch");
      }
      location.hash = "feedback/owned-desktop/" + attempt.id;
    } catch (error) {
      if (current()) feedbackMessage = error.status === 409 ? "所选原记录或反馈保存空间暂不满足要求，已有材料保留。请重新读取记录；本次请求不会自动重试。" :
        "反馈素材准备结果尚未确认，未重发请求。原记录仍保留；可再次明确打开并核对已保存素材。";
    } finally {
      if (feedbackAttempt === attempt) feedbackAttempt = null;
      if (inView()) render();
    }
  });
  control("refresh").addEventListener("click", manualRefresh);
  document.getElementById("refresh")?.addEventListener("click", manualRefresh);
  function chooseStep(index) {
    if (!inView() || !Number.isSafeInteger(index) || index < 0 || index >= (review?.steps.length || 0)) return;
    pausePlayback(); stepIndex = index; renderStep();
  }
  control("step").addEventListener("change", () => chooseStep(Number(control("step").value)));
  control("jump-cast").addEventListener("click", () => chooseStep(castIndex()));
  control("first").addEventListener("click", () => chooseStep(0));
  control("play").addEventListener("click", () => {
    if (!inView() || !review || review.steps.length < 2 || !framePair) return;
    if (playing) { pausePlayback("已暂停回看。"); return; }
    playing = true; setText("play", "暂停播放");
    if (stepIndex + 1 >= review.steps.length) { stepIndex = 0; renderStep(); }
    else scheduleStep(framePair);
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden && playing) pausePlayback("已暂停回看。");
  });
  for (const [name, delta] of [["step-prev", -1], ["step-next", 1]]) control(name).addEventListener("click", () => {
    if (control(name).disabled) return;
    chooseStep(stepIndex + delta);
  });
  function enterOrLeave() {
    cancelCatalog(); clearReview();
    if (!inView()) return;
    known = false; render(); readCatalog();
  }
  window.addEventListener("hashchange", enterOrLeave);
  window.addEventListener("pagehide", () => { cancelCatalog(); clearReview(); });
  window.addEventListener("pageshow", event => { if (event.persisted) enterOrLeave(); });
  enterOrLeave();
})();
