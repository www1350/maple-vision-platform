"use strict";

(() => {
  const control = name => document.getElementById("desktop-observation-" + name);
  const view = document.getElementById("view-desktop-observation");
  if (!view) return;
  const select = control("window"), start = control("start"), stop = control("stop");
  const refreshWindows = control("windows-refresh"), refreshStatus = control("refresh");
  const states = new Set(["preparing", "running", "stop_requested", "finalizing", "finished", "failed", "interrupted"]);
  const terminalStates = new Set(["finished", "failed", "interrupted"]);
  const stateNames = {
    preparing:"准备开始", running:"正在观察", stop_requested:"正在停止", finalizing:"等待保存",
    finished:"已结束", failed:"未能完成", interrupted:"已中断"
  };
  const reasons = {
    frame_limit:"已达到本次帧数上限，观察已结束。",
    duration_limit:"已达到本次时间上限，观察已结束。",
    manual_stop:"本次观察已按停止请求结束。",
    focus_lost:"目标窗口已离开前台，本次观察已结束。",
    window_changed:"目标窗口的身份或尺寸发生变化，观察已结束。",
    window_identity_changed:"目标窗口的身份发生变化，观察已结束。",
    window_missing:"目标窗口已不可用，观察已结束。",
    window_closed:"目标窗口已关闭，观察已结束。",
    capture_size_changed:"目标窗口的画面尺寸发生变化，观察已结束。",
    frame_expired:"画面已超过本次允许的时限，观察已结束。",
    frame_stale:"画面已超过本次允许的时限，观察已结束。",
    stale_frame:"画面已超过本次允许的时限，观察已结束。",
    frame_order_invalid:"画面的先后顺序异常，观察已结束。",
    clock_rollback:"计时状态发生变化，观察已结束。",
    manual_takeover:"已由人工接管，本次观察已结束。",
    observation_failed:"画面读取未能完成，本次观察已结束。",
    evidence_byte_limit:"已达到本次保存空间上限，观察已结束。",
    frame_byte_limit:"本次画面超出可保存的大小，观察已结束。",
    service_closed:"工作台正在关闭，本次观察已结束。",
    service_restarted:"上次观察已中断，不会自动恢复。",
    process_interrupted:"上次观察没有完成保存，已保留现场，不会自动恢复。",
    seal_failed:"最终记录未能完整保存，已保留现有画面与失败现场。"
  };
  let catalog = null, current = null, known = false, operation = null;
  let actionError = "", readError = "", startingTitle = "";
  let revision = 0, reader = null, pollTimer = null, displayTimer = null;
  let windows = new Map(), windowsLoaded = false, historySignature = null, readyDeadline = 0;

  const inView = () => location.hash === "#desktop-observation";
  const isId = value => typeof value === "string" && /^[A-Za-z0-9_-]{1,100}$/.test(value);
  const sessionPath = id => "sessions/" + encodeURIComponent(id);
  const setText = (name, value) => {
    const node = control(name), next = String(value);
    if (node.textContent !== next) node.textContent = next;
  };
  const visible = (name, value) => control(name).classList.toggle("hidden", !value);

  function validDetail(value) {
    return value && isId(value.id) && states.has(value.state) &&
      value.terminal === terminalStates.has(value.state) && value.mode === "raw-window" &&
      value.input_enabled === false && value.owner_identity === "unconfirmed" && value.model_calls === 0 &&
      value.recognition_enabled !== true &&
      Number.isSafeInteger(value.completed_frames) && value.completed_frames >= 0 && value.completed_frames <= 300 &&
      typeof value.stop_requested === "boolean" && typeof value.verified === "boolean" &&
      Number.isFinite(value.ready_in_ms) && value.ready_in_ms >= 0 &&
      (value.window_title === undefined || typeof value.window_title === "string") &&
      (value.created_at === undefined || typeof value.created_at === "string") &&
      (value.terminal_reason === null || typeof value.terminal_reason === "string") &&
      (value.viewer_member === null || value.viewer_member === "index.html");
  }

  function validCatalog(value) {
    return value && typeof value.available === "boolean" && typeof value.closing === "boolean" &&
      Array.isArray(value.sessions) && value.sessions.every(validDetail) &&
      new Set(value.sessions.map(item => item.id)).size === value.sessions.length &&
      (value.active_id === null || (isId(value.active_id) &&
        value.sessions.some(item => item.id === value.active_id)));
  }

  async function request(path, body, controller = new AbortController()) {
    const timeout = setTimeout(() => controller.abort(), 10000);
    try {
      const response = await fetch("/api/desktop-observation" + (path ? "/" + path : ""), {
        method:body === undefined ? "GET" : "POST", credentials:"same-origin", cache:"no-store",
        ...(body === undefined ? {} : {headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)}),
        signal:controller.signal
      });
      if (!response.ok) {
        const error = new Error("窗口观察请求未完成");
        error.status = response.status;
        throw error;
      }
      return await response.json();
    } finally { clearTimeout(timeout); }
  }

  function activeSession() {
    return catalog?.sessions.find(item => !item.terminal || item.id === catalog.active_id) || null;
  }
  function atCapacity() {
    return Number.isSafeInteger(catalog?.limits?.max_jobs) && catalog.limits.max_jobs > 0 &&
      catalog.sessions.length >= catalog.limits.max_jobs;
  }
  function selectedWindow() {
    const item = windows.get(select.value);
    return item && performance.now() < item.expires ? item : null;
  }
  function renderErrors() {
    const messages = [actionError, readError].filter(Boolean);
    setText("error", messages.join("\n"));
    visible("error", messages.length > 0);
  }
  function renderControls() {
    const active = activeSession(), blocked = Boolean(operation || active || !known || !catalog?.available || catalog.closing || atCapacity());
    refreshWindows.disabled = blocked;
    select.disabled = blocked || windows.size === 0;
    start.disabled = blocked || !selectedWindow();
    stop.disabled = Boolean(operation || !current || current.terminal || current.stop_requested || current.state === "finalizing");
    refreshStatus.disabled = Boolean(operation || reader);
    setText("start", operation === "start" ? "正在提交开始请求…" : "开始只读观察");
    setText("stop", operation === "stop" ? "正在提交停止请求…" :
      current && !current.terminal && (current.stop_requested || current.state === "finalizing") ? "正在停止 / 等待保存" : "请求停止");
    setText("windows-refresh", operation === "windows" ? "正在读取窗口…" : "刷新窗口清单");
  }
  function terminalText(item) {
    return reasons[item.terminal_reason] || (item.state === "interrupted" ? "上次观察已中断，不会自动恢复。" :
      item.state === "failed" ? "本次观察未能完成，已保留现有记录。" : "本次观察已结束。");
  }
  function renderCurrent() {
    const item = current, preparing = item && !item.terminal && item.state === "preparing" && !item.stop_requested;
    let state = item ? stateNames[item.state] : known ? "尚未开始" : "状态未确认";
    let message = item ? "" : "请刷新窗口清单并选择窗口，然后点击开始。";
    let tone = item?.terminal ? item.state === "finished" ? item.verified ? "success" : "" : "failed" : item ? "running" : "";
    if (item) {
      if (item.terminal) {
        message = terminalText(item) + (item.verified && item.viewer_member === "index.html" ? " 可在下方回看已保存的画面。" : " 本次暂无通过校验的回看页面。");
      } else if (item.stop_requested || item.state === "stop_requested" || item.state === "finalizing") {
        state = "正在停止 / 等待保存";
        message = item.stop_requested ? "停止请求已收到，正在等待画面读取或保存完成。最终结果尚未确认，请稍候。" :
          "正在完成本次观察的保存。最终结果尚未确认，请稍候。";
      } else if (preparing) {
        message = "请自行切回选中的目标窗口。准备期间不会自动聚焦或恢复窗口。";
      } else {
        message = "正在保存目标窗口画面。请保持目标窗口在前台；不会识别人物或发送输入。";
      }
    }
    if (!known) {
      state = item ? "上次读取：" + state : "状态未确认";
      message = "尚未取得最新状态。不会自动开始或重复观察，请重新读取状态。";
    }
    if (operation === "start") { state = "正在提交"; message = "正在请求开始观察，请稍候。"; tone = "running"; }
    if (operation === "stop") { state = "正在请求停止"; message = "正在提交停止请求；当前尚未确认结束，请等待保存完成。"; }
    setText("state", state);
    control("state").className = "badge" + (tone ? " " + tone : "");
    setText("target", operation === "start" ? startingTitle : item ?
      (typeof item.window_title === "string" && item.window_title ? item.window_title : "所选窗口") : "尚未开始观察。");
    setText("frames-label", known ? "已保存帧数" : "已保存帧数（上次读数）");
    setText("frames", operation === "start" ? 0 : item?.completed_frames || 0);
    setText("status", message);
    visible("countdown", Boolean(preparing && known && !operation));
    if (preparing) {
      const seconds = Math.max(0, Math.ceil((readyDeadline - performance.now()) / 1000));
      setText("countdown", seconds > 0 ? "请在 " + seconds + " 秒内自行切回目标窗口，并保持在前台。" :
        "准备时间已到，正在等待服务确认。请保持目标窗口在前台。");
    }
  }
  function renderHistory() {
    if (!catalog) return;
    const entries = catalog.sessions.filter(item => item.terminal), signature = JSON.stringify(entries);
    if (historySignature === signature) return;
    historySignature = signature;
    setText("history-count", entries.length);
    setText("history-empty", "尚无已结束的观察。完成一次观察后，可在这里回看。");
    visible("history-empty", entries.length === 0);
    const rows = entries.map(item => {
      const row = document.createElement("article"), body = document.createElement("div");
      const title = document.createElement("h3"), meta = document.createElement("div"), result = document.createElement("p");
      row.className = "observation-history-entry";
      title.textContent = typeof item.window_title === "string" && item.window_title ? item.window_title : "窗口观察记录";
      meta.className = "observation-history-meta";
      const date = new Date(item.created_at), time = document.createElement("span"), count = document.createElement("span");
      time.textContent = Number.isNaN(date.valueOf()) ? "时间未记录" : date.toLocaleString("zh-CN", {hour12:false});
      count.textContent = stateNames[item.state] + " · 已保存 " + item.completed_frames + " 帧";
      meta.append(time, count);
      result.textContent = terminalText(item);
      body.append(title, meta, result); row.append(body);
      if (item.verified && item.viewer_member === "index.html") {
        const link = document.createElement("a");
        link.className = "button subtle"; link.textContent = "回看画面 ↗";
        link.href = "/api/desktop-observation/" + sessionPath(item.id) + "/files/index.html";
        link.target = "_blank"; link.rel = "noopener noreferrer";
        link.setAttribute("aria-label", "回看“" + title.textContent + "”的已保存画面（新标签页）");
        row.append(link);
      } else {
        const note = document.createElement("p"); note.textContent = "记录尚不可回看"; row.append(note);
      }
      return row;
    });
    control("history").replaceChildren(...rows);
  }
  function render() {
    renderControls(); renderCurrent(); renderHistory(); renderErrors();
    visible("availability", Boolean(catalog && (!catalog.available || catalog.closing || atCapacity())));
    if (catalog) {
      setText("availability", catalog.closing ? "工作台正在关闭，暂不能开始新的观察；已有观察仍在等待保存。" :
        atCapacity() ? "本机观察记录已达到保存数量上限，暂不能开始新的观察。现有记录仍可回看。" :
        "当前电脑无法开始窗口观察，已保存的记录仍可回看。采集窗口画面需要 Windows 环境。");
      const limits = catalog.limits;
      if (Number.isSafeInteger(limits?.max_frames) && Number.isFinite(limits?.max_duration_ms)) {
        setText("limits", "本次最多 " + limits.max_frames + " 帧，最多安排 " + (limits.max_duration_ms / 1000) + " 秒的观察；保存可能稍晚完成。");
      }
    }
  }
  function cancelRead() {
    revision++; reader?.abort(); reader = null;
    clearTimeout(pollTimer); pollTimer = null;
  }
  function schedulePoll(delay) {
    clearTimeout(pollTimer);
    if (!inView() || operation) return;
    pollTimer = setTimeout(readCatalog, delay ?? (activeSession() ? 600 : 2000));
  }
  async function readCatalog() {
    if (!inView() || operation || reader) return;
    const serial = ++revision, controller = new AbortController(); reader = controller;
    renderControls();
    try {
      const data = await request("", undefined, controller);
      if (serial !== revision) return;
      if (!validCatalog(data)) throw new Error("窗口观察状态无效");
      catalog = data;
      current = data.sessions.find(item => !item.terminal) || data.sessions.find(item => item.id === data.active_id) ||
        data.sessions.find(item => item.id === current?.id) || data.sessions[0] || null;
      readyDeadline = performance.now() + (current?.ready_in_ms || 0);
      known = true; readError = ""; render();
    } catch {
      if (serial !== revision) return;
      known = false; readError = "未能读取最新观察状态。请检查工作台连接，再点击“重新读取状态”。"; render();
    } finally {
      if (serial === revision) { reader = null; renderControls(); schedulePoll(); }
    }
  }
  function acceptDetail(data) {
    if (!validDetail(data)) throw new Error("窗口观察状态无效");
    current = data;
    catalog.sessions = [data, ...catalog.sessions.filter(item => item.id !== data.id)];
    catalog.active_id = data.terminal ? null : data.id;
    readyDeadline = performance.now() + data.ready_in_ms;
    known = true; readError = "";
  }
  function resetWindows(message) {
    windows = new Map(); windowsLoaded = false;
    select.replaceChildren(new Option("请先刷新窗口清单", "")); select.value = "";
    setText("window-note", message);
  }
  function expireSelection() {
    if (!windowsLoaded || operation) return;
    for (const [token, item] of windows) if (performance.now() >= item.expires) windows.delete(token);
    if (select.value && !windows.has(select.value)) {
      select.value = "";
      setText("window-note", "窗口选择已过期，请重新刷新清单并选择窗口。");
    } else if (!windows.size) setText("window-note", "窗口清单已过期，请重新刷新后选择窗口。");
    renderControls();
  }
  function mutationStarted(kind) {
    cancelRead(); operation = kind; actionError = ""; render();
  }
  function mutationFinished() { operation = null; render(); schedulePoll(0); }

  refreshWindows.addEventListener("click", async () => {
    if (refreshWindows.disabled || !inView()) return;
    mutationStarted("windows"); resetWindows("正在读取本机窗口…"); renderControls();
    const requestedAt = performance.now();
    try {
      const data = await request("windows", {});
      if (!Array.isArray(data.windows) || !data.windows.every(item =>
        typeof item.selection_token === "string" && item.selection_token.length > 0 &&
        Number.isFinite(item.expires_in_ms) && item.expires_in_ms > 0 && typeof item.identity?.title === "string") ||
        new Set(data.windows.map(item => item.selection_token)).size !== data.windows.length) {
        throw new Error("窗口清单无效");
      }
      const choices = [new Option("请选择一个窗口", "")];
      data.windows.forEach((item, index) => {
        const title = item.identity.title || "未命名窗口";
        windows.set(item.selection_token, {title, expires:requestedAt + item.expires_in_ms});
        choices.push(new Option((index + 1) + " · " + title, item.selection_token));
      });
      select.replaceChildren(...choices); select.value = ""; windowsLoaded = data.windows.length > 0;
      setText("window-note", data.windows.length ? "请明确选择一个窗口。窗口选择会在短时间后过期；过期后需重新刷新。" :
        "没有可观察的窗口。请打开目标窗口后，再刷新清单。");
      expireSelection();
    } catch {
      resetWindows("窗口清单未能读取，请稍后重新刷新。");
      actionError = "未能读取本机窗口。请确认工作台支持窗口观察，然后重新刷新。";
    } finally { mutationFinished(); }
  });
  select.addEventListener("change", () => {
    expireSelection();
    const item = selectedWindow();
    if (item) setText("window-note", "已选择“" + item.title + "”。点击开始后，请在 3 秒内自行切回该窗口。");
    renderControls();
  });
  control("form").addEventListener("submit", async event => {
    event.preventDefault(); expireSelection();
    const item = selectedWindow(), token = select.value;
    if (start.disabled || !item || !inView()) return;
    startingTitle = item.title;
    mutationStarted("start");
    resetWindows("本次窗口选择已使用。下一次观察需重新刷新并选择。");
    try { acceptDetail(await request("start", {selection_token:token})); }
    catch (error) {
      known = false;
      actionError = error.status === 409 ? "本次观察未能开始。请读取当前状态，检查窗口选择、已有观察或保存限额，再按需刷新窗口清单。" :
        error.status === 503 ? "当前暂不能开始窗口观察。已保存的记录仍可回看。" :
        error.status === 422 ? "窗口选择无效，请读取状态后重新刷新并选择窗口。" :
        "开始请求的结果暂未确认。请以重新读取的当前状态为准；不会自动重试。";
    } finally { mutationFinished(); }
  });
  stop.addEventListener("click", async () => {
    if (stop.disabled || !current || !inView()) return;
    const id = current.id;
    mutationStarted("stop");
    try {
      const data = await request(sessionPath(id) + "/stop", {});
      if (data.id !== id) throw new Error("停止结果不匹配");
      acceptDetail(data);
    } catch {
      known = false;
      actionError = "停止请求的结果暂未确认，尚不能确认观察已结束。请读取当前状态；必要时再次请求停止。";
    } finally { mutationFinished(); }
  });
  function manualRefresh() {
    if (!inView() || operation) return;
    actionError = ""; cancelRead(); readCatalog();
  }
  refreshStatus.addEventListener("click", manualRefresh);
  document.getElementById("refresh")?.addEventListener("click", manualRefresh);
  function enterOrLeave() {
    cancelRead(); clearTimeout(displayTimer); displayTimer = null;
    if (!inView()) return;
    known = false; render(); readCatalog();
    function tick() {
      if (!inView()) return;
      expireSelection(); renderCurrent(); displayTimer = setTimeout(tick, 250);
    }
    tick();
  }
  window.addEventListener("hashchange", enterOrLeave);
  window.addEventListener("pagehide", () => { cancelRead(); clearTimeout(displayTimer); });
  window.addEventListener("pageshow", event => { if (event.persisted) enterOrLeave(); });
  enterOrLeave();
})();
