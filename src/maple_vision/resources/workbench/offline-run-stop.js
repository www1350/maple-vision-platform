"use strict";
// A stop request closes future offline actions; only a sealed result reports stopped.
(() => {
  const ids = /^[0-9a-f]{32}$/, hashes = /^[0-9a-f]{64}$/;
  const requestStates = new Set(["absent", "recorded", "incomplete", "unavailable"]);
  const stopStates = new Set(["not_requested", "requested", "stopped", "interrupted", "error", "unconfirmed"]);
  const jobStates = new Set(["queued", "running", "finished", "cancelled", "interrupted", "error"]);
  const operations = new Map();
  let generation = 0, reading = 0, target = "", targetRevision = -1;
  let projection = null, readFailure = "";

  const object = value => value !== null && typeof value === "object" && !Array.isArray(value);
  const invalid = message => Object.assign(new Error(message), {stopContract:true});
  const current = (id, revision, epoch) => activeView === "runs" && selected === id &&
    selectionRevision === revision && generation === epoch && target === id;

  function validRequest(value, id) {
    const fields = ["schema_version", "kind", "job_id", "attempt_id", "reason", "boundary_sequence", "timestamp_ms", "requested_at"];
    if (!object(value) || Object.keys(value).length !== fields.length || !fields.every(key => Object.hasOwn(value, key)) ||
        value.schema_version !== 1 || value.kind !== "offline-run-stop-request" || value.job_id !== id ||
        value.attempt_id !== id || value.reason !== "operator_stop" || !Number.isSafeInteger(value.boundary_sequence) ||
        value.boundary_sequence < 0 || value.boundary_sequence > 100000 || !Number.isSafeInteger(value.timestamp_ms) ||
        value.timestamp_ms !== value.boundary_sequence * 50 || typeof value.requested_at !== "string") return false;
    const stamp = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{6}))?\+00:00$/.exec(value.requested_at);
    if (!stamp || Number(stamp[1]) < 1 || stamp[7] === "000000") return false;
    const date = new Date(value.requested_at);
    return Number.isFinite(date.getTime()) && date.getUTCFullYear() === Number(stamp[1]) &&
      date.getUTCMonth() + 1 === Number(stamp[2]) && date.getUTCDate() === Number(stamp[3]) &&
      date.getUTCHours() === Number(stamp[4]) && date.getUTCMinutes() === Number(stamp[5]) && date.getUTCSeconds() === Number(stamp[6]);
  }

  function checked(value, id) {
    if (!object(value) || value.schema_version !== 1 || value.job_id !== id ||
        !requestStates.has(value.request_state) || !stopStates.has(value.stop_state) ||
        typeof value.can_request_stop !== "boolean" || !object(value.job) ||
        value.job.id !== id || value.job.kind !== "run" || !jobStates.has(value.job.state)) {
      throw invalid("停止状态与当前离线任务不匹配，请重新查询。");
    }
    if (value.request_state === "recorded" &&
        (!validRequest(value.request, id) || typeof value.request_sha256 !== "string" || !hashes.test(value.request_sha256))) {
      throw invalid("停止请求缺少与本任务绑定的原始记录。");
    }
    if (value.request_state === "absent" && (value.request !== null || value.request_sha256 !== null)) {
      throw invalid("停止请求的有无状态不一致。");
    }
    if (value.can_request_stop && (value.job.state !== "running" ||
        value.request_state !== "absent" || value.stop_state !== "not_requested")) {
      throw invalid("当前停止操作的可用状态不一致。");
    }
    if (value.stop_state === "requested" &&
        (value.request_state !== "recorded" || value.job.state !== "running")) {
      throw invalid("停止请求尚未取得有效的运行状态。");
    }
    if (value.stop_state === "stopped" && (value.job.state !== "finished" ||
        value.job.outcome !== "stopped" || value.request_state !== "recorded")) {
      throw invalid("尚未取得本任务已结束并保留停止记录的结果。");
    }
    return value;
  }

  function render() {
    const visible = activeView === "runs" && ids.test(target) && selected === target;
    const operation = operations.get(target), sending = operation?.pending && !operation.observed;
    const uncertain = operation?.state === "uncertain";
    const data = projection;
    const terminalWithoutRequest = data && data.request_state === "absent" &&
      data.job.state !== "running" && !sending && !uncertain;
    show("offline-run-stop", visible && !terminalWithoutRequest);
    show("offline-run-stop-request", visible && (data?.can_request_stop === true || sending));
    el("offline-run-stop-request").disabled = !visible || sending || data?.can_request_stop !== true;
    text("offline-run-stop-request", sending ? "正在请求停止…" : uncertain ? "再次请求停止同一任务" : "停止这个离线任务");
    show("offline-run-stop-read", visible && (!data || data.request_state !== "absent" || !!operation || !!readFailure));
    el("offline-run-stop-read").disabled = !visible;
    let message = "正在读取本任务的停止状态。";
    if (sending) message = "正在请求停止这个离线任务；任务结束后会保留已经发生的动作。";
    else if (readFailure) message = readFailure;
    else if (uncertain && (!data || data.request_state === "absent")) {
      message = "这次停止的结果尚未确认。可查询结果，或明确再次请求停止同一任务。";
    } else if (data?.request_state === "incomplete") {
      message = "停止请求的记录不完整，不能确认任务已停止。已有记录会保留，请查看任务结果。";
    } else if (data) {
      const messages = {
        requested:"停止请求已保存，正在结束当前操作并保留记录；尚未确认任务已经停止。",
        stopped:"离线任务已停止，已发生的动作和停止位置保存在本次记录中。",
        interrupted:"运行已中断，不能据此确认停止请求已完成；已有记录会保留。",
        error:"停止处理或任务执行出现错误；请查看任务结果，已有记录会保留。",
        unconfirmed:"已找到停止请求，但还不能确认任务已停止；请查询任务结果。",
      };
      message = messages[data.stop_state] || (data.can_request_stop
        ? "这个离线任务正在运行。停止会保留已经完成的动作。"
        : data.request_state === "unavailable" ? "当前无法确认停止状态，请查询任务结果。"
        : "任务正在结束当前操作并保存结果。");
    }
    text("offline-run-stop-status", message);
  }

  function reset() {
    generation++; reading++; target = ""; targetRevision = -1;
    projection = null; readFailure = ""; render();
  }

  function apply(value, id, fromRead = false) {
    projection = checked(value, id); readFailure = "";
    if (projection.request_state !== "absent" || projection.job.state !== "running") {
      const operation = operations.get(id);
      if (fromRead && operation?.pending) {
        operation.observed = true;
      } else if (operation?.state === "uncertain") operations.delete(id);
    }
    render();
  }

  async function read() {
    const id = target, revision = targetRevision, epoch = generation, ticket = ++reading;
    if (!ids.test(id) || !current(id, revision, epoch)) return;
    try {
      const value = await api("jobs/" + id + "/stop");
      if (!current(id, revision, epoch) || ticket !== reading) return;
      apply(value, id, true);
    } catch (error) {
      if (!current(id, revision, epoch) || ticket !== reading) return;
      projection = null;
      readFailure = error.stopContract ? error.message : "停止状态暂时无法读取，请查询任务结果。";
      render();
    }
  }

  async function inspect(data) {
    if (activeView !== "runs" || !data || data.kind !== "run" || !ids.test(data.id) || data.id !== selected) {
      reset(); return;
    }
    if (target !== data.id || targetRevision !== selectionRevision) {
      reset(); target = data.id; targetRevision = selectionRevision;
    }
    render(); await read();
  }

  async function request() {
    const id = target, revision = targetRevision, epoch = generation;
    if (!current(id, revision, epoch) || !projection?.can_request_stop || operations.get(id)?.state === "sending") return;
    const operation = {state:"sending", pending:true, observed:false}; operations.set(id, operation);
    reading++; readFailure = ""; render();
    try {
      const value = checked(await api("jobs/" + id + "/stop", {}), id);
      operation.pending = false;
      if (operations.get(id) === operation) operations.delete(id);
      if (!current(id, revision, epoch)) {
        if (activeView === "runs" && target === id && targetRevision === selectionRevision) render();
        return;
      }
      if (operation.observed) render();
      else { reading++; apply(value, id); }
    } catch (error) {
      operation.pending = false;
      if (operations.get(id) === operation) {
        if (operation.observed) operations.delete(id);
        else operation.state = "uncertain";
      }
      if (!current(id, revision, epoch)) {
        if (activeView === "runs" && target === id && targetRevision === selectionRevision) render();
        return;
      }
      if (operation.observed) render();
      else {
        reading++; projection = null;
        readFailure = "这次停止的结果尚未确认。页面不会自动重发，请查询同一任务的结果。";
        render();
      }
    }
    if (current(id, revision, epoch)) {
      // Refresh is a read only. It never issues a second stop or starts another job.
      try { await loadJob(); }
      catch { if (current(id, revision, epoch)) { readFailure = "运行结果暂未读到，请继续查询停止结果。"; render(); } }
    }
  }

  bind("offline-run-stop-request", "click", request);
  bind("offline-run-stop-read", "click", read);
  window.MapleOfflineRunStop = {inspect, reset, leave:reset, enter:() => {
    if (detail && selected) return inspect(detail);
    reset();
  }};
  render();
})();
