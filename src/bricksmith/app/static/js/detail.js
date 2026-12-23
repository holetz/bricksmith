// The detail of one dataset or model: a header, tabs whose state lives in the URL hash, and every block loading in
// parallel, each behind its own skeleton and error.
import { html, useState } from "./lib.js";
import { Badge, Crumbs, Facts, NOT_READ, Stale, ok, pending, useLimited, useResource, useSeries } from "./ui.js";
import { ago, atLeast } from "./format.js";
import { SeriesTab } from "./series.js";
import { AlertsTab } from "./alerts.js";
import { RunsTab } from "./runs.js";
import { MarksTab } from "./marks.js";
import { SettingsTab } from "./settings.js";
import { ReplayTab } from "./replay.js";
import { matchesAlert } from "./charts/core.js";

const TITLES = { series: "Series", alerts: "Alerts", runs: "Runs", marks: "Marks", settings: "Settings", replay: "Replay" };

// The head of one dataset or model: its state and routing facts as tags, what the overview knows of it, and the actions.
// The state and the gate are verdicts, so only a read that worked gives them. The other facts of the overview stay after a
// failed refresh, under the note that says they are older; what only the runs bring has no such note, so it is "not read".
function Head({ kind, name, rows, overview, runs, tabs, aimAt }) {
  const row = rows[0] || {};
  const run = (runs.data || [])[0] || {};
  const known = (value) => value || (overview.error && !overview.data ? NOT_READ : "");
  const ran = (value) => (ok(runs) ? value : runs.error ? NOT_READ : "");
  const gate = (ok(overview) && row.gate) || (ok(runs) && run.gate) || ((overview.error || runs.error) && NOT_READ);
  const task = known(row.task || ran(run.task_id));
  const last = known(ago(row.last_run) || ran(ago(run.finished_at)));
  const tag = (text) => (text ? html`<span class="tag">${text}</span>` : null);
  const facts = kind === "stability"
    ? [["Period", known(row.period)], ["Binning", known(row.version && "v" + row.version)], ["Owner", known(row.owner)], ["Task", task], ["Last run", last]]
    : [["Period", known(row.period)], ["Versions", known(rows.map((r) => "v" + r.version).join(", "))], ["Task", task], ["Last run", last]];
  return html`<header class="detail-head"><div>
      <div class="tags">${overview.error ? tag("State: " + NOT_READ) : row.status ? html`<${Badge} value=${row.status} />` : null}${tag(row.criticality && "Criticality: " + row.criticality)}${tag(row.domain)}
        ${tag(gate && "Gate: " + String(gate).replace(/_/g, " "))}</div>
      <h1 data-test="detail-title">${name}</h1>
      <${Facts} inline=${true} items=${facts} />
      ${overview.error && !overview.data ? pending(overview) : html`<${Stale} resource=${overview} />`}</div>
    <div class="page-actions">
      ${tabs.includes("marks") ? html`<button type="button" class="btn" onClick=${() => aimAt("marks", "mark")}>Mark a period</button>` : null}
      ${tabs.includes("settings") ? html`<button type="button" class="btn" onClick=${() => aimAt("settings", "")}>Try limits</button>` : null}
      ${kind === "stability" ? html`<button type="button" class="btn primary" onClick=${() => aimAt("marks", "reprocess")}>Reprocess periods</button>`
        : html`<button type="button" class="btn primary" onClick=${() => aimAt("replay", "")}>Rerun the job</button>`}</div></header>`;
}

export function Detail({ kind, name, tab, tick, policy, policyError, theme, nav, overview, rows: known = [], onError, onInfo, onDecided }) {
  const go = (next) => { location.hash = nav.href(name, next); };
  const [aim, setAim] = useState("");
  const query = "?name=" + encodeURIComponent(name);
  const base = "/api/" + kind + "/";
  const series = useSeries(base + "series" + query, tick);
  const alerts = useResource(base + "alerts" + query, tick, (r) => r.alerts);
  const actions = useResource(base + "actions" + query, tick, (r) => r.actions);
  const runs = useResource(base + "runs" + query, tick, (r) => r.runs);
  const marks = useLimited(kind === "stability" ? base + "marks" + query : "", tick, "marks");
  const settings = useResource("/api/settings?monitor=" + encodeURIComponent(kind) + "&name=" + encodeURIComponent(name),
    tick, (r) => r.settings);
  const [selected, setSelected] = useState(new Set());
  const [scope, setScope] = useState(null);

  const all = alerts.data || [];
  const rows = scope ? all.filter((row) => matchesAlert(row, scope)) : all;
  const live = new Set([...selected].filter((id) => all.some((r) => r.alert_id === id)));
  // After a decision only what it changes is read again: the alerts, the actions and the status (the overview).
  const reloadDecisions = async () => { await Promise.all([alerts.reload(), actions.reload(), onDecided ? onDecided() : null]); };
  const reload = async () => { await Promise.all([alerts.reload(), runs.reload(), series.reload(), marks.reload(), settings.reload()]); };

  const tabs = ["series", "alerts", "runs", ...(kind === "stability" ? ["marks"] : []),
    ...(settings.status === 404 ? [] : ["settings"]), ...(kind === "model" ? ["replay"] : [])];
  const current = tabs.includes(tab) ? tab : "series";
  const counted = (read, none) => (read.error ? ` (${NOT_READ})` : read.data && (read.data.length || none) ? ` (${atLeast(read.data.length, Boolean(read.cut))})` : "");
  const count = { alerts: counted(alerts, true), marks: counted(marks, false) };
  const openAlerts = (next) => { setScope(next); go("alerts"); };

  return html`<div class="stack" data-test="detail">
    <${Crumbs} items=${[...nav.crumbs.slice(0, -1), { text: nav.title, href: nav.href(), testid: "back" }, { text: name }]} />
    <${Head} kind=${kind} name=${name} rows=${known} overview=${overview} runs=${runs} tabs=${tabs} aimAt=${(next, form) => { setAim(form); go(next); }} />
    <div class="tabs" role="tablist">${tabs.map((id) => html`<button type="button" role="tab" class="tab" id=${"tab-" + id}
      aria-selected=${id === current} onClick=${() => { setAim(""); go(id); }}>${TITLES[id]}${count[id] || ""}</button>`)}</div>
    ${current === "alerts" && scope ? html`<div class="scope-chip" data-test="alerts-scope">Alerts of ${scope.text}
      <button type="button" class="btn small" onClick=${() => setScope(null)}>Show all alerts</button></div>` : null}
    <div role="tabpanel" class="stack" aria-labelledby=${"tab-" + current} data-test=${"panel-" + current}>
      ${current === "series" ? html`<${SeriesTab} kind=${kind} resource=${series} alerts=${alerts} marks=${marks} theme=${theme} onOpenAlerts=${openAlerts}
        openMarks=${() => go("marks")} />` : null}
      ${current === "alerts" ? html`<${AlertsTab} kind=${kind} name=${name} resource=${alerts} rows=${rows} policy=${policy} policyError=${policyError}
        selected=${live} setSelected=${setSelected} reloadDecisions=${reloadDecisions} onError=${onError} openSeries=${() => go("series")}
        openRuns=${() => go("runs")} actions=${actions} series=${series} theme=${theme} />` : null}
      ${current === "runs" ? html`<${RunsTab} resource=${runs} />` : null}
      ${current === "marks" ? html`<${MarksTab} name=${name} resource=${marks} reload=${reload} onError=${onError} aim=${aim} />` : null}
      ${current === "settings" ? html`<${SettingsTab} kind=${kind} name=${name} resource=${settings} reload=${reload}
        onError=${onError} series=${series} theme=${theme} />` : null}
      ${current === "replay" ? html`<${ReplayTab} name=${name} onError=${onError} onInfo=${onInfo} reload=${reload} />` : null}
    </div>
  </div>`;
}
