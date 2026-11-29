// The monitoring workspace page: no build step, data written only as text (never as markup).
"use strict";

const $ = (id) => document.getElementById(id);
const state = { kind: "", name: "", points: [] };

function showError(message) {
  $("err").textContent = message || "";
}

async function api(path, body) {
  const init = body
    ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }
    : {};
  const reply = await fetch(path, init);
  const data = await reply.json();
  if (!reply.ok) throw new Error(data.error || String(reply.status));
  return data;
}

function fill(table, columns, rows, pick) {
  table.replaceChildren();
  const head = table.insertRow();
  columns.forEach((column) => {
    const th = document.createElement("th");
    th.textContent = column;
    head.appendChild(th);
  });
  rows.forEach((row) => {
    const tr = table.insertRow();
    if (pick) {
      tr.className = "pick";
      tr.onclick = () => pick(row);
    }
    columns.forEach((column) => {
      const td = tr.insertCell();
      const value = row[column];
      td.textContent = value === null || value === undefined ? "" : String(value);
      if (column === "status" || column === "light") td.className = value || "";
    });
  });
}

// One overview row per dataset and per model version (the latest monitoring period of each).
function entities(monitors) {
  const rows = (monitors.stability || []).map((r) => ({
    monitor: "stability", name: r.dataset, status: r.status, period: r.latest_period,
    open_alerts: r.open_alerts, red: r.red, yellow: r.yellow, last_run: r.last_run_at,
  }));
  const latest = new Map();
  (monitors.model || []).forEach((r) => {
    const key = r.model + "\u0000" + r.model_version;
    const seen = latest.get(key);
    if (!seen || String(r.monitoring_period) > String(seen.monitoring_period)) latest.set(key, r);
  });
  latest.forEach((r) => rows.push({
    monitor: "model", name: r.model, version: r.model_version, status: r.light, period: r.monitoring_period,
    red: r.red, yellow: r.yellow, errors: r.errors,
  }));
  return rows;
}

async function loadOverview() {
  try {
    showError();
    const monitors = (await api("/api/overview")).monitors;
    const columns = ["monitor", "name", "version", "status", "period", "open_alerts", "red", "yellow", "last_run"];
    fill($("entities"), columns, entities(monitors), (row) => openDetail(row.monitor, row.name));
    $("age").textContent = "loaded " + new Date().toLocaleTimeString();
  } catch (error) {
    showError(error.message);
  }
}

function options(select, values) {
  const keep = select.value;
  select.replaceChildren();
  ["", ...values].forEach((value) => {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = value || "(all)";
    select.appendChild(option);
  });
  if (values.includes(keep)) select.value = keep;
  else if (select.id !== "segment" && values.length) select.value = values[0];
}

const period = (point) => point.period ?? point.monitoring_period;
const query = () => "?name=" + encodeURIComponent(state.name);

async function openDetail(kind, name) {
  state.kind = kind;
  state.name = name;
  document.body.className = kind;
  $("detail").hidden = false;
  $("title").textContent = kind + ": " + name;
  await refresh();
}

async function refresh() {
  try {
    showError();
    const base = "/api/" + state.kind + "/";
    const points = (await api(base + "series" + query())).series;
    const distinct = (field) => [...new Set(points.map((p) => p[field]).filter((v) => v))].sort();
    options($("column"), distinct("column"));
    options($("metric"), distinct("metric"));
    options($("segment"), distinct("segment"));
    state.points = points;
    draw();
    fill($("alerts"), ["alert_id", "severity", "effective_state", "state", "action", "valid_until", "message"],
      (await api(base + "alerts" + query())).alerts);
    fill($("runs"), ["started_at", "status", "gate", "latest_period", "red", "yellow", "message"],
      (await api(base + "runs" + query())).runs);
    if (state.kind === "stability") {
      fill($("marks"), ["period", "mark", "reason", "author", "valid_until"],
        (await api(base + "marks" + query())).marks);
    }
  } catch (error) {
    showError(error.message);
  }
}

const COLORS = { red: "#b00020", yellow: "#9a6700", green: "#1a7f37" };
const finite = (value) => value !== null && value !== "" && value !== undefined && Number.isFinite(Number(value));

function draw() {
  const svg = $("chart");
  svg.replaceChildren();
  const column = $("column").value, metric = $("metric").value, segment = $("segment").value;
  const shown = state.points.filter((p) =>
    (!column || p.column === column) && (!metric || p.metric === metric) && (p.segment || "") === segment);
  const ys = shown.flatMap((p) => [p.value, p.trend_lower, p.trend_upper]).filter(finite).map(Number);
  if (!shown.length || !ys.length) return;
  const lo = Math.min(...ys), hi = Math.max(...ys), span = hi - lo || 1;
  const x = (i) => 30 + i * (660 / Math.max(shown.length - 1, 1));
  const y = (v) => 220 - ((Number(v) - lo) / span) * 200;
  const ns = "http://www.w3.org/2000/svg";
  const element = (name, attributes) => {
    const node = document.createElementNS(ns, name);
    Object.entries(attributes).forEach(([k, v]) => node.setAttribute(k, v));
    svg.appendChild(node);
    return node;
  };
  const band = shown.map((p, i) => [p, i]).filter(([p]) => finite(p.trend_lower) && finite(p.trend_upper));
  if (band.length) {
    const upper = band.map(([p, i]) => x(i) + "," + y(p.trend_upper));
    const lower = band.slice().reverse().map(([p, i]) => x(i) + "," + y(p.trend_lower));
    element("polygon", { points: [...upper, ...lower].join(" "), fill: "#cfe0ff" });
  }
  const line = shown.map((p, i) => [p, i]).filter(([p]) => finite(p.value));
  element("polyline", { points: line.map(([p, i]) => x(i) + "," + y(p.value)).join(" "), fill: "none", stroke: "#333" });
  line.forEach(([p, i]) => {
    const color = COLORS[p.light || p.status] || "#666";
    const dot = element("circle", {
      cx: x(i), cy: y(p.value), r: p.mark ? 6 : 3, fill: color, stroke: p.mark ? "#000" : "none",
    });
    const title = document.createElementNS(ns, "title");
    title.textContent = period(p) + " " + p.value + (p.mark ? " [" + p.mark + "]" : "");
    dot.appendChild(title);
  });
}

function form(id, send) {
  $(id).onsubmit = async (event) => {
    event.preventDefault();
    const body = Object.fromEntries([...new FormData(event.target)].filter(([, v]) => v));
    try {
      showError();
      await send(body);
      event.target.reset();
      await refresh();
    } catch (error) {
      showError(error.message);
    }
  };
}

document.addEventListener("DOMContentLoaded", () => {
  ["column", "metric", "segment"].forEach((id) => { $(id).onchange = draw; });
  form("actform", (body) => api("/api/" + state.kind + "/action", { ...body, name: state.name }));
  form("markform", (body) => {
    const unmark = body.mark === "unmark";
    if (unmark) delete body.mark;
    return api(unmark ? "/api/stability/unmark" : "/api/stability/mark", { ...body, name: state.name });
  });
  form("redoform", (body) => api("/api/stability/reprocess", body));
  loadOverview();
});
