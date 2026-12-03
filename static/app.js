// CloudPulse dashboard: polls the FastAPI backend and renders charts + explainable alerts.
const REFRESH_MS = 5000;
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

// Selected machine: "server" = the computer CloudPulse runs on; others are agents (agent.py).
let HOST = localStorage.getItem("cloudpulse_host") || "server";
const isLocal = () => HOST === "server";
const withHost = (path) => path + (path.includes("?") ? "&" : "?") + "host=" + encodeURIComponent(HOST);

async function api(path, opts) {
  if (!opts && path !== "/api/hosts") path = withHost(path);   // every read is for the selected machine
  const r = await fetch(path, opts);
  if (r.status === 401) { location.href = "/login"; throw new Error("not authenticated"); }
  if (!r.ok) throw new Error(`${path}: ${r.status}`);
  return r.json();
}

Chart.defaults.color = "#8b95ab";
Chart.defaults.borderColor = "#26304a";
const lineOpts = (max) => ({
  animation: false, responsive: true, interaction: { mode: "index", intersect: false },
  scales: { x: { ticks: { maxTicksLimit: 8 } }, y: { beginAtZero: true, ...(max ? { max } : {}) } },
  elements: { point: { radius: 0 }, line: { tension: 0.3, borderWidth: 2 } },
});
const ds = (label, color) => ({ label, data: [], borderColor: color, backgroundColor: color + "22", fill: true });
const fds = (label, color) => ({ label, data: [], borderColor: color, borderDash: [6, 4], fill: false, spanGaps: true });
const usageChart = new Chart($("#chart-usage"), { type: "line", data: { labels: [], datasets: [ds("CPU", "#4c8dff"), ds("Memory", "#b36bff"), fds("CPU forecast", "#4c8dff"), fds("Memory forecast", "#b36bff")] }, options: lineOpts(100) });
const healthChart = new Chart($("#chart-health"), { type: "line", data: { labels: [], datasets: [{ ...ds("Health", "#2ecc71"), fill: true }] },
  options: { ...lineOpts(100), plugins: { legend: { display: false } }, scales: { x: { display: false }, y: { min: 0, max: 100, ticks: { stepSize: 50 } } } } });
const netChart = new Chart($("#chart-net"), { type: "line", data: { labels: [], datasets: [ds("Upload", "#2ecc71"), ds("Download", "#f5a623")] }, options: lineOpts() });
const diskChart = new Chart($("#chart-disk"), { type: "line", data: { labels: [], datasets: [ds("Disk", "#ff7a59")] }, options: lineOpts(100) });

const fmtTime = (ts) => new Date(ts * 1000).toLocaleTimeString();
const fmtUptime = (s) => { const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60); return `${d}d ${h}h ${m}m`; };

function setCard(res, value, text, status, pct) {
  const card = $(`#card-${res}`);
  card.className = `card ${status}`;
  $(`#v-${res}`).textContent = value;
  $(`#s-${res}`).textContent = text;
  const bar = card.querySelector(".bar i");
  if (bar) bar.style.width = `${Math.min(pct, 100)}%`;
}

async function refreshCurrent() {
  try {
    const m = await api("/api/metrics/current");
    setCard("cpu", `${m.cpu.toFixed(1)}%`, m.status.cpu, m.status.cpu, m.cpu);
    setCard("memory", `${m.memory.toFixed(1)}%`, `${m.memory_used_gb ?? "?"} / ${m.memory_total_gb ?? "?"} GB`, m.status.memory, m.memory);
    setCard("disk", `${m.disk.toFixed(1)}%`, `${m.disk_free_gb ?? "?"} GB available of ${m.disk_total_gb ?? "?"} GB`, m.status.disk, m.disk);
    setCard("network", `${(m.net_up_mbps + m.net_down_mbps).toFixed(2)} MB/s`, `↑ ${m.net_up_mbps} ↓ ${m.net_down_mbps}`, m.status.network, 0);
    $("#v-uptime").textContent = m.uptime_seconds ? fmtUptime(m.uptime_seconds) : "–";
    const o = $("#overall"); o.className = `badge ${m.overall}`; o.textContent = m.overall === "normal" ? "Healthy" : m.overall;
  } catch (e) { $("#overall").textContent = "waiting for data"; }
}

async function refreshHistory() {
  try {
    const [rows, fc] = await Promise.all([api("/api/metrics/history?minutes=15"), api("/api/forecast").catch(() => ({}))]);
    const labels = rows.map((r) => fmtTime(r.timestamp));
    netChart.data.labels = diskChart.data.labels = labels;
    const pc = fc.cpu?.projection || [], pm = fc.memory?.projection || [];
    const future = (pc.length ? pc : pm).map((p) => fmtTime(p.timestamp));
    usageChart.data.labels = labels.concat(future);
    const pad = (n) => Array(n).fill(null);
    usageChart.data.datasets[0].data = rows.map((r) => r.cpu);
    usageChart.data.datasets[1].data = rows.map((r) => r.memory);
    const join = (proj, key) => proj.length && rows.length ? pad(rows.length - 1).concat([rows.at(-1)[key]], proj.map((p) => p.value)) : [];
    usageChart.data.datasets[2].data = join(pc, "cpu");
    usageChart.data.datasets[3].data = join(pm, "memory");
    healthChart.data.labels = labels;
    healthChart.data.datasets[0].data = rows.map((r) => r.health ?? null);
    healthChart.update();
    renderForecast(fc);
    netChart.data.datasets[0].data = rows.map((r) => r.net_up_mbps);
    netChart.data.datasets[1].data = rows.map((r) => r.net_down_mbps);
    diskChart.data.datasets[0].data = rows.map((r) => r.disk);
    usageChart.update(); netChart.update(); diskChart.update();
  } catch (e) { console.error(e); }
}

async function refreshProcesses() {
  try {
    const procs = await api(`/api/processes?sort=${$("#proc-sort").value}&limit=8`);
    $("#proc-table tbody").innerHTML = procs.map((p) => `<tr><td>${p.pid}</td><td>${esc(p.name)}</td><td>${p.cpu}</td><td>${p.memory}</td></tr>`).join("");
  } catch (e) { console.error(e); }
}

const openAlerts = new Set();
async function refreshAlerts() {
  try {
    const q = new URLSearchParams({ hours: $("#f-hours").value });
    if ($("#f-sev").value) q.set("severity", $("#f-sev").value);
    if ($("#f-res").value) q.set("resource", $("#f-res").value);
    const [alerts, sum] = await Promise.all([api(`/api/alerts?${q}`), api("/api/alerts/summary")]);
    $("#s-alerts").textContent = `24h alerts: ${sum.critical} critical, ${sum.warning} warning`;
    if (!alerts.length) { $("#alerts").innerHTML = '<p class="muted">No alerts match. The system looks healthy.</p>'; return; }
    $("#alerts").innerHTML = alerts.map(renderAlert).join("");
    document.querySelectorAll(".alert").forEach((d) => d.addEventListener("toggle", () => d.open ? openAlerts.add(d.dataset.id) : openAlerts.delete(d.dataset.id)));
  } catch (e) { console.error(e); }
}

function renderAlert(a) {
  const ex = a.explanation || {};
  const procs = (a.processes || []).length
    ? `<b>Processes at the time:</b><table><tr><th>PID</th><th>Name</th><th>CPU %</th><th>Mem %</th></tr>${a.processes.map((p) => `<tr><td>${p.pid}</td><td>${esc(p.name)}</td><td>${p.cpu}</td><td>${p.memory}</td></tr>`).join("")}</table>` : "";
  return `<details class="alert ${a.severity} ${a.acknowledged ? "acked" : ""}" data-id="${a.id}" ${openAlerts.has(String(a.id)) ? "open" : ""}>
    <summary><span class="badge ${a.severity}">${a.severity}</span><span class="t">${esc(a.title)}</span>
      <span class="muted">${a.kind} · ${new Date(a.timestamp * 1000).toLocaleString()}</span></summary>
    <div class="body"><dl>
      <dt>What happened</dt><dd>${esc(ex.what_happened)}</dd>
      <dt>Affected resource</dt><dd>${esc(ex.resource)}</dd>
      <dt>Why triggered</dt><dd>${esc(ex.why_triggered)}</dd>
      <dt>Severity</dt><dd>${esc(ex.severity)}</dd>
      <dt>Impact</dt><dd>${esc(ex.impact)}</dd></dl>
      ${renderRootCause(a.root_cause)}
      <b>Recommended actions:</b><ol>${(a.recommendations || []).map((r) => `<li>${esc(r)}</li>`).join("")}</ol>
      ${procs}
      <div class="heal" id="heal-${a.id}"><button class="fix" onclick="loadFixes(${a.id})">Fix it: show self-healing actions</button></div>
      ${a.acknowledged ? '<span class="muted">Acknowledged</span>' : `<button onclick="ack(${a.id})">Acknowledge</button>`}
    </div></details>`;
}

function renderRootCause(rc) {
  if (!rc) return "";
  const items = [...(rc.suspects || []).map((s) => `<li>Process <code>${esc(s.name)}</code> (PID ${s.pid}): ${esc(s.reason)}</li>`),
    ...(rc.correlated || []).map((c) => `<li>${esc(c.label)} ${esc(c.direction)} (correlation r = ${c.r})</li>`)];
  return `<div class="rootcause"><b>Root-cause analysis:</b> ${esc(rc.summary)}${items.length ? `<ul>${items.join("")}</ul>` : ""}</div>`;
}

const RES = { cpu: "CPU", memory: "Memory", disk: "Disk" };
function fmtEta(s) {
  if (s == null) return null;
  if (s < 90) return `${s} s`;
  if (s < 5400) return `${Math.round(s / 60)} min`;
  if (s < 172800) return `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`;
  return `${Math.floor(s / 86400)} d ${Math.round((s % 86400) / 3600)} h`;
}
function renderForecast(fc) {
  const keys = Object.keys(RES).filter((k) => fc[k]);
  if (!keys.length) return;
  $("#forecast").innerHTML = keys.map((k) => {
    const f = fc[k], eta = fmtEta(f.eta_seconds);
    const headline = eta ? `Reaches ${f.target}% in ~${eta}` : f.trend === "falling" ? "Trending down" : "No limit in sight";
    const rate = `${f.slope_per_hour >= 0 ? "+" : ""}${f.slope_per_hour.toFixed(2)}% per hour`;
    return `<div class="fc ${f.at_risk ? "risk" : ""}"><h4>${RES[k]} <span class="trend ${f.trend}">${f.trend}</span></h4>
      <div class="eta">${headline}</div>
      <div class="meta">Now ${f.current}% · trend ${rate}<br>Confidence ${f.confidence}% (R² ${f.r2}) · ${f.samples} samples${f.at_risk ? "<br><b style='color:var(--warn)'>Early-warning alert raised</b>" : ""}</div>
      <div class="conf"><i style="width:${f.confidence}%"></i></div></div>`;
  }).join("");
}

async function refreshHealth() {
  try {
    const h = await api("/api/health-score");
    const color = h.score >= 75 ? "var(--ok)" : h.score >= 50 ? "var(--warn)" : "var(--crit)";
    const arc = $("#g-arc");
    arc.style.strokeDashoffset = 314.16 * (1 - h.score / 100);
    arc.style.stroke = color;
    $("#g-score").textContent = h.score;
    $("#g-grade").textContent = h.grade;
    $("#h-breakdown").innerHTML = h.breakdown.length
      ? h.breakdown.map((b) => `<li><span>${esc(b.reason)}</span><span class="pts">${b.points}</span></li>`).join("")
      : '<li><span>No pressure, alerts or risks detected</span><span class="ok">100</span></li>';
  } catch (e) {}
}

async function refreshIncidents() {
  try {
    const list = await api("/api/incidents?hours=24");
    if (!list.length) { $("#incidents").innerHTML = '<p class="muted">No incidents in the last 24 hours.</p>'; return; }
    const dur = (i) => { const s = Math.round((i.end || Date.now() / 1000) - i.start); return s >= 60 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${s}s`; };
    $("#incidents").innerHTML = list.map((i) => `<div class="incident ${i.severity}">
      <span class="badge ${i.severity}">${i.severity}</span>
      <div><div class="t">#${i.id} ${esc(i.title)} <span class="status-${i.status}">${i.status}</span></div>
        <div class="when">${new Date(i.start * 1000).toLocaleString()} · ${dur(i)} · ${i.alert_count} alert(s) · ${i.resources.map((r) => RES[r] || "Network").join(", ")}</div></div>
      <div class="actions"><a href="/incidents/${i.id}/report" target="_blank">View report</a><a href="/api/incidents/${i.id}/report.md">Markdown</a></div></div>`).join("");
  } catch (e) {}
}

// ---------- self-healing ----------
const healCache = {};
async function loadFixes(alertId) {
  const box = $(`#heal-${alertId}`);
  box.innerHTML = '<span class="muted">Loading actions…</span>';
  try {
    const r = await api(`/api/alerts/${alertId}/actions`);
    healCache[alertId] = r.actions;
    if (!r.enabled) { box.innerHTML = `<span class="muted">${esc(r.reason || "Self-healing is disabled on this server.")}</span>`; return; }
    if (!r.actions.length) { box.innerHTML = '<span class="muted">No automatic fix for this alert type; follow the recommended actions above.</span>'; return; }
    box.innerHTML = `<b>Self-healing actions</b> <span class="muted">(each shows a preview before anything changes)</span><div class="fixes">${
      r.actions.map((x, i) => `<button class="fix risk-${x.risk}" onclick="previewFix(${alertId}, ${i})" title="${esc(x.summary)}">${esc(x.label)}${x.target.name ? `: ${esc(x.target.name)}` : ""} <small>${x.risk} risk</small></button>`).join("")
    }</div>`;
  } catch (e) { box.innerHTML = `<span class="err">${esc(e.message)}</span>`; }
}

async function previewFix(alertId, i) {
  const x = healCache[alertId][i], box = $(`#heal-${alertId}`);
  try {
    const r = await fetch("/api/actions/preview", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action: x.type, target: x.target }) });
    const p = await r.json();
    if (!r.ok) { box.insertAdjacentHTML("beforeend", `<p class="err">${esc(p.detail)}</p>`); return; }
    const extra = p.sample?.length ? `\n\nExamples:\n${p.sample.join("\n")}` : "";
    if (!confirm(`${p.label} (${p.risk} risk)\n\nThis will: ${p.will_do}${extra}\n\nProceed?`)) return;
    const e = await fetch("/api/actions/execute", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: x.type, target: p.target, alert_id: alertId, confirm: true }) });
    const res = await e.json();
    box.insertAdjacentHTML("beforeend", `<p class="${e.ok && res.ok ? "okmsg" : "err"}">${esc(e.ok ? res.message : res.detail)}</p>`);
    refreshActions();
  } catch (err) { box.insertAdjacentHTML("beforeend", `<p class="err">${esc(err.message)}</p>`); }
}

async function refreshActions() {
  try {
    const log = await api("/api/actions/log?limit=20");
    if (!log.length) return;
    const L = { throttle_process: "Throttle process", terminate_process: "Stop process", clean_temp_files: "Clean temp files" };
    $("#actions-log").innerHTML = `<table><thead><tr><th>Time</th><th>By</th><th>Action</th><th>Result</th></tr></thead><tbody>${
      log.map((a) => `<tr><td>${new Date(a.timestamp * 1000).toLocaleString()}</td><td>${esc(a.actor)}</td><td>${L[a.action] || esc(a.action)}${a.alert_id ? ` <span class="muted">(alert #${a.alert_id})</span>` : ""}</td>
        <td class="${a.ok ? "okmsg" : "err"}">${a.ok ? "✓" : "✗"} ${esc(a.message)}</td></tr>`).join("")}</tbody></table>`;
  } catch (e) {}
}

async function ack(id) { await api(`/api/alerts/${id}/ack`, { method: "POST" }); refreshAlerts(); }

function startCountdown(b, seconds) {
  const end = Date.now() + seconds * 1000;
  b.disabled = true;
  b.classList.add("running");
  const tick = () => {
    const left = Math.max(0, Math.ceil((end - Date.now()) / 1000));
    b.textContent = left > 0 ? `Stress test: ${left}s left` : "Run stress test";
    b.style.setProperty("--pct", `${100 * (1 - left / seconds)}%`);
    if (left > 0) setTimeout(tick, 250); else { b.disabled = false; b.classList.remove("running"); }
  };
  tick();
}

let HOSTS = [];
async function refreshHosts() {
  HOSTS = await api("/api/hosts");
  if (!HOSTS.some((h) => h.id === HOST)) HOST = "server";
  const sel = $("#host-sel");
  sel.innerHTML = HOSTS.map((h) => `<option value="${esc(h.id)}">${h.online ? "●" : "○"} ${esc(h.name)}${h.local ? "" : h.online ? "" : " (offline)"}</option>`).join("")
    || '<option value="server">this server</option>';
  sel.value = HOST;
  await showHostInfo();
}

async function showHostInfo() {
  const h = HOSTS.find((x) => x.id === HOST);
  if (isLocal()) {
    const s = await api("/api/system");
    $("#sysinfo").textContent = `${s.hostname} · ${s.os} · ${s.cpu_cores} cores`;
  } else {
    const seen = h?.last_seen ? `last data ${fmtTime(h.last_seen)}` : "no data yet";
    $("#sysinfo").textContent = `${h?.name ?? HOST} · ${h?.os ?? "agent"}${h?.cores ? ` · ${h.cores} cores` : ""} · via agent · ${seen}`;
  }
  // Stress test and fix-it actions act on the server's own machine only
  $("#stress").hidden = !isLocal();
  $("#report-link").href = `/report?host=${encodeURIComponent(HOST)}`;
}

function selectHost(id) {
  HOST = id; localStorage.setItem("cloudpulse_host", id);
  [usageChart, healthChart, netChart, diskChart].forEach((c) => { c.data.labels = []; c.data.datasets.forEach((d) => (d.data = [])); c.update(); });
  ["cpu", "memory", "disk", "network"].forEach((r) => setCard(r, "–", "", "", 0));
  showHostInfo().catch(() => {});
  tickAll();
}

function tickAll() { refreshCurrent(); refreshHistory(); refreshAlerts(); refreshProcesses(); refreshHealth(); refreshIncidents(); refreshActions(); }

async function init() {
  try {
    await refreshHosts();
  } catch (e) { $("#sysinfo").textContent = "backend unreachable"; }
  $("#host-sel").addEventListener("change", (e) => selectHost(e.target.value));
  setInterval(refreshHosts, 30000);
  try {
    const st = await api("/api/demo/stress/status");
    if (st.running) startCountdown($("#stress"), st.seconds_left);
  } catch (e) {}
  try {
    const me = await api("/api/me");
    if (me.auth) { const b = $("#logout"); b.hidden = false; b.title = `Signed in as ${me.user}`;
      b.onclick = async () => { await fetch("/api/logout", { method: "POST" }); location.href = "/login"; }; }
  } catch (e) {}
  ["#f-sev", "#f-res", "#f-hours"].forEach((s) => $(s).addEventListener("change", refreshAlerts));
  $("#proc-sort").addEventListener("change", refreshProcesses);
  $("#stress").addEventListener("click", async () => {
    const b = $("#stress");
    if (!confirm("Load every CPU core for 45 seconds to demonstrate detection?")) return;
    try {
      const r = await api("/api/demo/stress?seconds=45", { method: "POST" });
      startCountdown(b, r.seconds);
    } catch (e) { alert("Could not start: " + e.message); }
  });
  tickAll(); setInterval(tickAll, REFRESH_MS);
}
init();
