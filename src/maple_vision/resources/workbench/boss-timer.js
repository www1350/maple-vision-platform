(() => {
  "use strict";
  const root = document.getElementById("boss-timer");
  if (!root) return;
  const endpoint = "/api/player-tools/boss-timer";
  root.innerHTML = `
    <section class="panel" aria-labelledby="boss-timer-heading">
      <div class="panel-heading"><h2 id="boss-timer-heading">BOSS 分线计时</h2></div>
      <div class="acceptance-panel-body">
        <form>
          <div class="acceptance-context">
            <label>BOSS 名称<input name="boss" list="boss-timer-names" maxlength="64" required></label>
            <label>频道<input name="channel" list="boss-timer-channels" type="number" min="1" max="9999" step="1" required></label>
            <label>自定间隔（可选）<input name="interval" type="number" min="1" step="1"></label>
            <label>间隔单位<select name="unit"><option value="60">分钟</option><option value="1">秒</option><option value="3600">小时</option></select></label>
          </div>
          <datalist id="boss-timer-names"></datalist><datalist id="boss-timer-channels"></datalist>
          <button type="submit" class="button primary">登记现在</button>
          <p class="field-help">按本机时间登记到秒。填写间隔后，按该次登记估算下次时间。</p>
        </form>
        <p role="status" aria-live="polite"></p>
        <div class="panel-heading"><h3>登记历史</h3><button type="button" class="button subtle" data-action="refresh">刷新记录</button></div>
        <p class="field-help" data-empty>尚无登记记录。</p>
        <div class="table-scroll" hidden><table>
          <thead><tr><th>BOSS</th><th>频道</th><th>登记时间</th><th>自定间隔</th><th>下次估算</th></tr></thead>
          <tbody></tbody>
        </table></div>
        <button type="button" class="button subtle hidden" data-action="more">查看更早记录</button>
      </div>
    </section>`;
  const form = root.querySelector("form");
  const fields = form.elements;
  const status = root.querySelector("[role=status]");
  const submit = form.querySelector("button");
  const more = root.querySelector("[data-action=more]");
  const body = root.querySelector("tbody");
  let records = [], cursor = null, requestNumber = 0, pending = null, clock = null;

  function stamp(seconds) {
    const d = new Date(seconds * 1000);
    const pad = n => String(n).padStart(2, "0");
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) +
      " " + pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":" + pad(d.getSeconds());
  }

  function intervalText(value) {
    if (value % 3600 === 0) return (value / 3600) + " 小时";
    if (value % 60 === 0) return (value / 60) + " 分钟";
    return value + " 秒";
  }

  function tick() {
    const now = Math.floor(Date.now() / 1000);
    for (const label of body.querySelectorAll("[data-due]")) {
      const remaining = Number(label.dataset.due) - now;
      label.textContent = remaining > 0 ?
        "距估算 " + [Math.floor(remaining / 3600), Math.floor(remaining / 60) % 60, remaining % 60]
          .map(n => String(n).padStart(2, "0")).join(":") : "已到估算时刻";
    }
  }

  function active() {
    return location.hash === "#player-tools" && !document.hidden;
  }

  function schedule() {
    if (clock !== null) window.clearInterval(clock);
    clock = null;
    if (active() && body.querySelector("[data-due]")) {
      tick();
      clock = window.setInterval(tick, 1000);
    }
  }

  function choices(selector, values) {
    const options = Array.from(new Set(values), value => {
      const option = document.createElement("option");
      option.value = value;
      return option;
    });
    root.querySelector(selector).replaceChildren(...options);
  }

  function render() {
    const latest = new Set();
    const rows = records.map(record => {
      const group = JSON.stringify([record.boss, record.channel]);
      const row = document.createElement("tr");
      row.dataset.recordId = record.id;
      row.insertCell().textContent = record.boss;
      row.insertCell().textContent = String(record.channel);
      const identity = document.createElement("details");
      const time = document.createElement("summary");
      time.textContent = stamp(record.recorded_at);
      const serial = document.createElement("code");
      serial.textContent = "登记编号 " + record.id;
      identity.append(time, serial);
      row.insertCell().append(identity);
      row.insertCell().textContent = record.interval_seconds === null ? "—" : intervalText(record.interval_seconds);
      const estimate = row.insertCell();
      if (record.interval_seconds === null) {
        estimate.textContent = "—";
      } else {
        const due = record.recorded_at + record.interval_seconds;
        estimate.textContent = stamp(due);
        if (!latest.has(group)) {
          const countdown = document.createElement("small");
          countdown.className = "job-id";
          countdown.dataset.due = String(due);
          estimate.append(countdown);
        }
      }
      latest.add(group);
      return row;
    });
    body.replaceChildren(...rows);
    root.querySelector("[data-empty]").hidden = records.length > 0;
    root.querySelector(".table-scroll").hidden = !records.length;
    more.classList.toggle("hidden", cursor === null);
    choices("#boss-timer-names", records.map(record => record.boss));
    choices("#boss-timer-channels", records.map(record => String(record.channel)));
    schedule();
  }

  async function load(append = false) {
    if (append && cursor === null) return;
    const number = ++requestNumber;
    const before = append ? cursor : null;
    more.disabled = true;
    try {
      const response = await fetch(before === null ? endpoint : endpoint + "?before=" + before);
      if (!response.ok) throw new Error();
      const page = await response.json();
      if (number !== requestNumber) return;
      records = append ? records.concat(page.records) : page.records;
      cursor = page.next_before;
      render();
    } catch {
      if (number === requestNumber) status.textContent = "读取登记历史失败，请刷新记录。";
    } finally {
      if (number === requestNumber) more.disabled = false;
    }
  }

  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled || !form.reportValidity()) return;
    const boss = fields.boss.value.trim();
    const channel = fields.channel.valueAsNumber;
    const interval = fields.interval.value === "" ? null : fields.interval.valueAsNumber * Number(fields.unit.value);
    if (!boss || (interval !== null && (!Number.isSafeInteger(interval) || interval < 1 || interval > 31536000))) {
      status.textContent = "请填写 BOSS 名称，自定间隔可留空或填写 1 秒至 365 天。";
      return;
    }
    const values = {boss, channel, interval_seconds: interval};
    const key = JSON.stringify(values);
    if (!pending || pending.key !== key) pending = {key, id: crypto.randomUUID().replaceAll("-", "")};
    submit.disabled = true;
    try {
      const response = await fetch(endpoint, {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({id: pending.id, ...values}),
      });
      if (!response.ok) throw new Error();
      const saved = await response.json();
      pending = null;
      status.textContent = "已登记 " + saved.boss + " · " + saved.channel + " 频道 · " + stamp(saved.recorded_at);
      await load();
    } catch {
      status.textContent = "尚未收到登记回执，可用相同内容再次提交或刷新记录。";
    } finally {
      submit.disabled = false;
    }
  });

  root.querySelector("[data-action=refresh]").addEventListener("click", () => {
    status.textContent = "";
    load();
  });
  more.addEventListener("click", () => load(true));
  function enter() {
    schedule();
    if (active()) load();
  }
  window.addEventListener("hashchange", enter);
  window.addEventListener("pageshow", enter);
  window.addEventListener("pagehide", () => {
    if (clock !== null) window.clearInterval(clock);
    clock = null;
  });
  document.addEventListener("visibilitychange", enter);
  enter();
})();
