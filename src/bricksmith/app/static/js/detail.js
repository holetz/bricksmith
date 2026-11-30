// The detail of one dataset or model: a header, tabs whose state lives in the URL hash, and every block loading in
// parallel, each behind its own skeleton and error.
import { html, useState } from "./lib.js";
import { useResource } from "./ui.js";
import { SeriesTab } from "./series.js";
import { AlertsTab } from "./alerts.js";
import { RunsTab } from "./runs.js";
import { MarksTab } from "./marks.js";
import { SettingsTab } from "./settings.js";
import { ReplayTab } from "./replay.js";
import { matchesAlert } from "./charts/core.js";

const TITLES = { series: "Series", alerts: "Alerts", runs: "Runs", marks: "Marks", settings: "Settings", replay: "Replay" };
const KIND = { stability: "Dataset", model: "Model" };

export function Detail({ kind, name, tab, tick, policy, theme, go, back, onError, onInfo }) {
  const query = "?name=" + encodeURIComponent(name);
  const base = "/api/" + kind + "/";
  const series = useResource(base + "series" + query, tick, (r) => r.series);
  const alerts = useResource(base + "alerts" + query, tick, (r) => r.alerts);
  const runs = useResource(base + "runs" + query, tick, (r) => r.runs);
  const marks = useResource(kind === "stability" ? base + "marks" + query : "", tick, (r) => r.marks);
  const settings = useResource("/api/settings?monitor=" + encodeURIComponent(kind) + "&name=" + encodeURIComponent(name),
    tick, (r) => r.settings);
  const [selected, setSelected] = useState(new Set());
  const [scope, setScope] = useState(null);

  const all = alerts.data || [];
  const rows = scope ? all.filter((row) => matchesAlert(row, scope)) : all;
  const live = new Set([...selected].filter((id) => all.some((r) => r.alert_id === id)));
  const reload = async () => { await Promise.all([alerts.reload(), runs.reload(), series.reload(), marks.reload(), settings.reload()]); };

  const tabs = ["series", "alerts", "runs", ...(kind === "stability" ? ["marks"] : []),
    ...(settings.status === 404 ? [] : ["settings"]), ...(kind === "model" ? ["replay"] : [])];
  const current = tabs.includes(tab) ? tab : "series";
  const count = alerts.data ? ` (${alerts.data.length})` : "";

  return html`<div class="stack" data-test="detail">
    <div class="breadcrumb">
      <button type="button" class="btn" onClick=${back}>← Overview</button>
      <span class="subtle">${KIND[kind]}</span><span class="title" data-test="detail-title">${name}</span>
    </div>
    <div class="tabs" role="tablist">${tabs.map((id) => html`<button type="button" role="tab" class="tab" id=${"tab-" + id}
      aria-selected=${id === current} onClick=${() => go(id)}>${TITLES[id]}${id === "alerts" ? count : ""}</button>`)}</div>
    ${current === "alerts" && scope ? html`<div class="scope-chip" data-test="alerts-scope">Alerts of ${scope.text}
      <button type="button" class="btn" onClick=${() => setScope(null)}>Show all alerts</button></div>` : null}
    <div role="tabpanel" aria-labelledby=${"tab-" + current} data-test=${"panel-" + current}>
      ${current === "series" ? html`<${SeriesTab} resource=${series} theme=${theme} onOpenAlerts=${(next) => { setScope(next); go("alerts"); }} />` : null}
      ${current === "alerts" ? html`<${AlertsTab} kind=${kind} name=${name} resource=${alerts} rows=${rows} policy=${policy}
        selected=${live} setSelected=${setSelected} reload=${reload} onError=${onError} />` : null}
      ${current === "runs" ? html`<${RunsTab} resource=${runs} />` : null}
      ${current === "marks" ? html`<${MarksTab} name=${name} resource=${marks} reload=${reload} onError=${onError} />` : null}
      ${current === "settings" ? html`<${SettingsTab} kind=${kind} name=${name} resource=${settings} reload=${reload}
        onError=${onError} />` : null}
      ${current === "replay" ? html`<${ReplayTab} name=${name} onError=${onError} onInfo=${onInfo} reload=${reload} />` : null}
    </div>
  </div>`;
}
