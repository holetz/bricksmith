// The monitoring workspace page: no build step, data written only as text (never as markup).
"use strict";

const $ = (id) => document.getElementById(id);
const state = {
  kind: "", name: "", points: [], alerts: [], marks: [], selected: new Set(), policy: null, setseen: "",
};

function showError(message) {
  $("err").textContent = message || "";
}

async function api(path, body) {
  const init = body
    ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }
    : {};
  const reply = await fetch(path, init);
  const data = await reply.json();
  if (!reply.ok) {
    const error = new Error(data.error || String(reply.status));
    error.status = reply.status;
    throw error;
  }
  return data;
}

// Today plus some days, as YYYY-MM-DD (the policy's today, so the bounds match the server's).
function addDays(day, days) {
  const date = new Date(day + "T00:00:00Z");
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0, 10);
}

// The alert queue: a checkbox per alert for bulk decisions, a pending badge until a run folds the decision.
function fillAlerts(rows) {
  const table = $("alerts");
  const columns = ["alert_id", "severity", "effective_state", "state", "action", "valid_until", "message"];
  state.alerts = rows;
  state.selected = new Set([...state.selected].filter((id) => rows.some((r) => r.alert_id === id)));
  table.replaceChildren();
  const head = table.insertRow();
  ["", ...columns, ""].forEach((column) => {
    const th = document.createElement("th");
    th.textContent = column;
    head.appendChild(th);
  });
  rows.forEach((row) => {
    const tr = table.insertRow();
    tr.className = "pick";
    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = state.selected.has(row.alert_id);
    box.onclick = (event) => event.stopPropagation();
    box.onchange = () => (box.checked ? state.selected.add(row.alert_id) : state.selected.delete(row.alert_id));
    tr.insertCell().appendChild(box);
    columns.forEach((column) => {
      const value = row[column];
      tr.insertCell().textContent = value === null || value === undefined ? "" : String(value);
    });
    const badge = tr.insertCell();
    if (row.pending) {
      badge.textContent = "pending";
      badge.className = "pending";
    }
    tr.onclick = () => { $("actform").elements.alert_id.value = row.alert_id; };
  });
}

const seenOf = (id) => state.alerts.find((r) => r.alert_id === id)?.seen;

// Bound the end date to the decision: ignore up to the project maximum (pre-filled with its default), snooze up to
// its own maximum, and no date for a closure or an analysis; the resolution only for a closure.
function syncDecision() {
  const policy = state.policy;
  const action = $("action").value;
  const until = $("until");
  $("resolution").hidden = action !== "closed";
  until.disabled = !policy || (action !== "ignore" && action !== "snooze");
  if (until.disabled) {
    until.value = "";
    return;
  }
  const max = action === "snooze" ? policy.snooze_max_days : policy.ignore_max_days;
  until.min = policy.today;
  until.max = addDays(policy.today, max);
  until.value = action === "snooze" ? addDays(policy.today, 1) : policy.ignore_until;
}

async function loadPolicy() {
  try {
    state.policy = (await api("/api/policy")).policy;
    syncDecision();
  } catch (error) {
    showError(error.message);
  }
}

function resolutions() {
  const values = (state.policy?.resolutions || {})[state.kind] || [];
  const select = $("resolution");
  select.replaceChildren();
  values.forEach((value) => {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = value;
    select.appendChild(option);
  });
}

function decide(body) {
  if (body.action !== "ignore" && body.action !== "snooze") delete body.valid_until;
  if (body.action !== "closed") delete body.resolution;
  if (state.selected.size) {
    delete body.alert_id;
    const targets = [...state.selected].map((id) => ({ name: state.name, alert_id: id, seen: seenOf(id) ?? "" }));
    return api("/api/" + state.kind + "/actions", { decision: body, targets }).then((reply) => {
      state.selected.clear();
      return reply;
    });
  }
  if (!body.alert_id) throw new Error("pick an alert: type its id or tick it in the queue");
  const seen = seenOf(body.alert_id);
  return api("/api/" + state.kind + "/action", { ...body, name: state.name, ...(seen === undefined ? {} : { seen }) });
}

function markSeen(body) {
  const held = state.marks.find((m) => m.period === body.period && !m.segment && !m.column && !m.metric);
  return held ? held.mark_id : "";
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
  state.selected.clear();
  $("replay").replaceChildren();
  resolutions();
  syncDecision();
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
    fillAlerts((await api(base + "alerts" + query())).alerts);
    fill($("runs"), ["started_at", "status", "gate", "latest_period", "red", "yellow", "message"],
      (await api(base + "runs" + query())).runs);
    if (state.kind === "stability") {
      state.marks = (await api(base + "marks" + query())).marks;
      fill($("marks"), ["period", "mark", "reason", "author", "valid_until"], state.marks);
    }
    await loadSettings();
  } catch (error) {
    showError(error.message);
  }
}

// The settings of the open entity: in effect, waiting for approval and the history (hidden without a table).
const settingsQuery = () => "?monitor=" + encodeURIComponent(state.kind) + "&name=" + encodeURIComponent(state.name);
const shown = (row) => ({ ...row, body: JSON.stringify(row.body) });

async function loadSettings() {
  let settings;
  try {
    settings = (await api("/api/settings" + settingsQuery())).settings;
  } catch (error) {
    $("settings").hidden = true;
    if (error.status !== 404) showError(error.message);
    return;
  }
  $("settings").hidden = false;
  const kind = $("setkind");
  if (kind.dataset.monitor !== state.kind) {
    options(kind, settings.kinds);
    kind.value = settings.kinds[0];
    kind.dataset.monitor = state.kind;
  }
  fill($("seteffective"), ["kind", "key", "body", "effective_from", "state", "author"], settings.effective.map(shown));
  fill($("setpending"), ["change_id", "kind", "key", "body", "direction", "author", "reason"],
    settings.pending.map(shown), (row) => { $("setdecideform").elements.change_id.value = row.change_id; });
  fill($("sethistory"), ["created_at", "change_id", "state", "kind", "key", "body", "author", "reason"],
    settings.history.map(shown));
}

// What a change would do: the value in effect, the direction, the diff and the alerts it opens or closes.
function describe(assessed) {
  const lines = ["direction: " + assessed.direction + (assessed.direction === "relax" ? " (needs an approver)" : "")];
  if (assessed.current) lines.push("in effect: " + JSON.stringify(assessed.current.body));
  assessed.diff.forEach((d) => lines.push(JSON.stringify(d)));
  const preview = assessed.preview;
  if (!preview.supported) lines.push(preview.note);
  else lines.push("colors changed: " + preview.changes.length + ", alerts opened: " + preview.opened.length
    + ", closed: " + preview.closed.length);
  return lines.join("\n");
}

async function changeSetting(event) {
  event.preventDefault();
  const go = event.submitter ? event.submitter.value : "preview";
  const body = Object.fromEntries([...new FormData(event.target)].filter(([, v]) => v));
  body.monitor = state.kind;
  body.name = state.name;
  try {
    showError();
    if (go === "preview") {
      const assessed = await api("/api/settings/preview", body);
      state.setseen = assessed.seen;
      $("setpreview").textContent = describe(assessed);
      return;
    }
    const done = await api("/api/settings/propose", { ...body, seen: state.setseen });
    $("setpreview").textContent = "saved " + done.change.change_id + " as " + done.change.state;
    event.target.reset();
    state.setseen = "";
  } catch (error) {
    if (error.status === 409) $("setpreview").textContent = "a newer change exists: preview again";
    showError(error.message);
  }
  await loadSettings();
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
      syncDecision();
      await refresh();
    } catch (error) {
      if (error.status === 409) await refresh(); // someone decided first: show their decision, then the refusal
      showError(error.message);
    }
  };
}

document.addEventListener("DOMContentLoaded", () => {
  ["column", "metric", "segment"].forEach((id) => { $(id).onchange = draw; });
  $("action").onchange = syncDecision;
  form("actform", decide);
  form("markform", (body) => {
    const unmark = body.mark === "unmark";
    if (unmark) delete body.mark;
    const seen = markSeen(body);
    return api(unmark ? "/api/stability/unmark" : "/api/stability/mark", { ...body, name: state.name, seen });
  });
  form("redoform", (body) => api("/api/stability/reprocess", body));
  $("setform").onsubmit = changeSetting;
  form("setdecideform", (body) => api("/api/settings/" + body.decision, body));
  $("replayform").onsubmit = async (event) => {
    event.preventDefault();
    try {
      showError();
      const asOf = event.target.elements.as_of.value;
      const path = "/api/model/replay" + query() + (asOf ? "&as_of=" + encodeURIComponent(asOf) : "");
      fill($("replay"), ["alert_id", "severity", "state", "action", "valid_until", "message"],
        (await api(path)).replay);
    } catch (error) {
      showError(error.message);
    }
  };
  form("rerunform", async () => {
    const started = (await api("/api/model/rerun", {})).rerun;
    $("age").textContent = "started run " + started.run_id + " of job " + started.job_id;
  });
  loadPolicy();
  loadOverview();
});
