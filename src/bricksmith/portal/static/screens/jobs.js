// The "jobs" screen: the bundle's Databricks jobs, their recent runs, the last day's failures and the next schedules.
// Every run state is written as a word with a symbol; colour only repeats it.
import { html, useResource, ResourceView } from "/static/js/kit.js";

const RUN = {
  succeeded: ["ok", "✓"], failed: ["critical", "✕"], running: ["running", "↻"],
  canceled: ["unknown", "⊘"], skipped: ["unknown", "–"], "never-run": ["unknown", "?"],
};

const STYLE = `
.jobs table { width: 100%; border-collapse: collapse; font-size: var(--text-sm); }
.jobs th, .jobs td { text-align: left; padding: var(--space-xs) var(--space-sm); border-bottom: 1px solid var(--border); vertical-align: top; }
.jobs th { color: var(--muted); font-weight: 600; }
.jobs .runs { display: flex; gap: var(--space-xs); flex-wrap: wrap; }
.jobs code { font-family: var(--mono); font-size: var(--text-sm); word-break: break-all; }
.jobs .note { color: var(--muted); font-size: var(--text-sm); }
.jobs section + section { margin-top: var(--space-md); }
`;

export function RunState({ state }) {
  const [tone, symbol] = RUN[state] || ["unknown", "?"];
  return html`<span class=${"state state-" + tone} data-run-state=${state}><span aria-hidden="true">${symbol}</span> ${state}</span>`;
}

const when = (iso) => (iso ? iso.replace("T", " ").replace("+00:00", " UTC") : "—");

function Schedule({ schedule }) {
  if (!schedule) return html`<span class="note">no schedule</span>`;
  return html`<div><code>${schedule.expression}</code> <span class="note">(${schedule.timezone})</span></div>
    <div data-test="next-run">${schedule.paused ? "paused" : schedule.next ? "next " + when(schedule.next) : schedule.note}</div>`;
}

function Failures({ failures }) {
  if (!failures.length) return html`<p class="note" data-test="no-failures">No failed run in the last 24 hours.</p>`;
  return html`<table data-test="failures"><thead><tr><th>Job</th><th>Run</th><th>Started</th><th>Message</th><th>Repair command</th></tr></thead>
    <tbody>${failures.map((f) => html`<tr data-run=${f.run_id}>
      <td>${f.job_name}</td>
      <td>${f.url ? html`<a href=${f.url} target="_blank" rel="noopener noreferrer">${f.run_id}</a>` : f.run_id} <${RunState} state=${f.state} /></td>
      <td>${when(f.started)}</td><td>${f.message || "—"}</td><td><code>${f.repair}</code></td>
    </tr>`)}</tbody></table>`;
}

function JobsTable({ jobs, actions }) {
  return html`<table data-test="jobs-table"><thead><tr><th>Job</th><th>Last run</th><th>Recent runs</th><th>Schedule</th><th>Command</th>${actions ? html`<th>Actions</th>` : null}</tr></thead>
    <tbody>${jobs.map((j) => html`<tr data-job=${j.job_id}>
      <td><strong>${j.name}</strong><div class="note">${j.job_id}</div></td>
      <td><${RunState} state=${j.last_state} /></td>
      <td><div class="runs">${j.runs.map((r) => html`<span title=${when(r.started)}><${RunState} state=${r.state} /></span>`)}</div></td>
      <td><${Schedule} schedule=${j.schedule} /></td>
      <td><code>${j.command}</code></td>
      ${actions ? html`<td>${actions(j)}</td>` : null}
    </tr>`)}</tbody></table>`;
}

export function JobsView({ data, actions }) {
  return html`<div class="jobs" data-test="jobs">
    <style>${STYLE}</style>
    <section class="card">
      <dl class="facts">
        <dt>Profile</dt><dd data-test="profile">${data.profile}</dd>
        <dt>Bundle</dt><dd data-test="bundle">${data.bundle || "no bundle name in databricks.yml: every job the profile sees"}</dd>
      </dl>
      ${data.capped ? html`<p class="note" data-test="capped">Showing the first ${data.cap} jobs.</p>` : null}
    </section>
    <section class="card"><h2>Failures in the last 24 hours</h2><${Failures} failures=${data.failures} /></section>
    <section class="card"><h2>Jobs</h2>${data.jobs.length ? html`<${JobsTable} jobs=${data.jobs} actions=${actions} />`
      : html`<p class="note" data-test="no-jobs">No job found for this bundle.</p>`}</section>
  </div>`;
}

export default function JobsScreen({ panel, tick }) {
  const jobs = useResource(`/api/panels/${encodeURIComponent(panel.id)}/jobs`, tick);
  return html`<${ResourceView} resource=${jobs}>${(data) => html`<${JobsView} data=${data} />`}<//>`;
}
