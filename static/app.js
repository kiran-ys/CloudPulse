// CloudPulse dashboard: polls the FastAPI backend and renders charts + explainable alerts.
const REFRESH_MS = 5000;
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

async function api(path, opts) {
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
const usageChart = new Chart($("#chart-usage"), { type: "line", data: { labels: [], datasets: [ds("CPU", "#4c8dff"), ds("Memory", "#b36bff")] }, options: lineOpts(100) });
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
    setCard("disk", `${m.disk.toFixed(1)}%`, `${m.disk_free_gb ?? "?"} GB free`, m.status.disk, m.disk);
    setCard("network", `${(m.net_up_mbps + m.net_down_mbps).toFixed(2)} MB/s`, `↑ ${m.net_up_mbps} ↓ ${m.net_down_mbps}`, m.status.network, 0);
    $("#v-uptime").textContent = m.uptime_seconds ? fmtUptime(m.uptime_seconds) : "–";
    const o = $("#overall"); o.className = `badge ${m.overall}`; o.textContent = m.overall === "normal" ? "Healthy" : m.overall;
  } catch (e) { $("#overall").textContent = "waiting for data"; }
}

async function refreshHistory() {
  try {
    const rows = await api("/api/metrics/history?minutes=15");
    const labels = rows.map((r) => fmtTime(r.timestamp));
    usageChart.data.labels = netChart.data.labels = diskChart.data.labels = labels;
    usageChart.data.datasets[0].data = rows.map((r) => r.cpu);
    usageChart.data.datasets[1].data = rows.map((r) => r.memory);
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
      <b>Recommended actions:</b><ol>${(a.recommendations || []).map((r) => `<li>${esc(r)}</li>`).join("")}</ol>
      ${procs}
      ${a.acknowledged ? '<span class="muted">Acknowledged</span>' : `<button onclick="ack(${a.id})">Acknowledge</button>`}
    </div></details>`;
}

async function ack(id) { await api(`/api/alerts/${id}/ack`, { method: "POST" }); refreshAlerts(); }

async function init() {
  try {
    const s = await api("/api/system");
    $("#sysinfo").textContent = `${s.hostname} · ${s.os} · ${s.cpu_cores} cores`;
  } catch (e) { $("#sysinfo").textContent = "backend unreachable"; }
  try {
    const me = await api("/api/me");
    if (me.auth) { const b = $("#logout"); b.hidden = false; b.title = `Signed in as ${me.user}`;
      b.onclick = async () => { await fetch("/api/logout", { method: "POST" }); location.href = "/login"; }; }
  } catch (e) {}
  ["#f-sev", "#f-res", "#f-hours"].forEach((s) => $(s).addEventListener("change", refreshAlerts));
  $("#proc-sort").addEventListener("change", refreshProcesses);
  const tick = () => { refreshCurrent(); refreshHistory(); refreshAlerts(); refreshProcesses(); };
  tick(); setInterval(tick, REFRESH_MS);
}
init();
