// The "jobs" screen: the bundle's Databricks jobs, their recent runs, the last day's failures and the next schedules.
// Every run state is written as a word with a symbol; colour only repeats it.
import { html, useResource, ResourceView, useState, api } from "/static/js/kit.js";

const RUN = {
  succeeded: ["ok", "✓"], failed: ["critical", "✕"], running: ["running", "↻"],
  canceled: ["unknown", "⊘"], skipped: ["unknown", "–"], "never-run": ["unknown", "?"],
};

// The screen's stylesheet, linked once (the portal's content security policy allows no inline style).
function linkStyle() {
  if (document.getElementById("jobs-screen-css")) return;
  const link = document.createElement("link");
  link.id = "jobs-screen-css";
  link.rel = "stylesheet";
  link.href = "/static/screens/jobs.css";
  document.head.appendChild(link);
}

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

// One write waiting for the person's word: what it does, the exact equivalent command, Confirm and Cancel.
function Confirm({ ask, done }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const go = async () => {
    setBusy(true);
    setError(null);
    try {
      done(await api(ask.path, { method: "POST", body: ask.body }));
    } catch (failure) {
      setError(failure.message);
      setBusy(false);
    }
  };
  return html`<div class="confirm card" role="alertdialog" aria-modal="false" aria-labelledby="jobs-confirm-title" data-test="confirm">
    <h2 id="jobs-confirm-title">${ask.title}</h2>
    <p>This starts work in the workspace now. It is the same as running:</p>
    <p><code data-test="confirm-command">${ask.command}</code></p>
    ${error ? html`<p class="error" role="alert" data-test="confirm-error"><strong>Refused</strong> ${error}</p>` : null}
    <div class="buttons">
      <button type="button" class="btn primary" data-test="confirm-go" disabled=${busy} onClick=${go}>${busy ? "Starting…" : "Confirm"}</button>
      <button type="button" class="btn" data-test="confirm-cancel" disabled=${busy} onClick=${() => done(null)}>Cancel</button>
    </div>
  </div>`;
}

// The failed tasks of one run and the cleaned end of each traceback, read from the workspace on demand.
function Diagnosis({ runId }) {
  const found = useResource(`/api/panels/jobs/diagnose?run_id=${encodeURIComponent(runId)}`, 0);
  return html`<${ResourceView} resource=${found}>${(data) => html`<div class="card" data-test="diagnosis" data-diagnosis=${data.run_id}>
    <h3>Run ${data.run_id}: ${data.state}${data.message ? ` — ${data.message}` : ""}</h3>
    ${data.failed_tasks.length ? data.failed_tasks.map((t) => html`<div key=${t.task_key} data-task=${t.task_key}>
      <strong>${t.task_key}</strong> <span class="note">${t.result}</span>
      ${t.message ? html`<p>${t.message}</p>` : null}
      ${t.traceback ? html`<pre data-test="traceback">${t.traceback}</pre>` : null}
    </div>`) : html`<p class="note">No failed task found.</p>`}
  </div>`}<//>`;
}

function Failures({ failures, actions, shown, show }) {
  if (!failures.length) return html`<p class="note" data-test="no-failures">No failed run in the last 24 hours.</p>`;
  return html`<table data-test="failures"><thead><tr><th>Job</th><th>Run</th><th>Started</th><th>Message</th><th>Repair command</th><th>Diagnosis</th>${actions ? html`<th>Actions</th>` : null}</tr></thead>
    <tbody>${failures.map((f) => html`<tr data-run=${f.run_id}>
      <td>${f.job_name}</td>
      <td>${f.url ? html`<a href=${f.url} target="_blank" rel="noopener noreferrer">${f.run_id}</a>` : f.run_id} <${RunState} state=${f.state} /></td>
      <td>${when(f.started)}</td><td>${f.message || "—"}</td><td><code>${f.repair}</code></td>
      <td><button type="button" class="btn" data-test="diagnose" onClick=${() => show(shown === f.run_id ? null : f.run_id)}>${shown === f.run_id ? "Hide" : "Diagnose"}</button></td>
      ${actions ? html`<td>${actions(f)}</td>` : null}
    </tr>`)}</tbody></table>
    ${shown ? html`<${Diagnosis} runId=${shown} key=${shown} />` : null}`;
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

export function JobsView({ data, actions, repairs }) {
  const [shown, show] = useState(null);
  return html`<div class="jobs" data-test="jobs">
    <section class="card">
      <dl class="facts">
        <dt>Profile</dt><dd data-test="profile">${data.profile}</dd>
        <dt>Bundle</dt><dd data-test="bundle">${data.bundle || "no bundle name in databricks.yml: every job the profile sees"}</dd>
      </dl>
      ${data.capped ? html`<p class="note" data-test="capped">Showing the first ${data.cap} jobs.</p>` : null}
    </section>
    <section class="card"><h2>Failures in the last 24 hours</h2><${Failures} failures=${data.failures} actions=${repairs} shown=${shown} show=${show} /></section>
    <section class="card"><h2>Jobs</h2>${data.jobs.length ? html`<${JobsTable} jobs=${data.jobs} actions=${actions} />`
      : html`<p class="note" data-test="no-jobs">No job found for this bundle.</p>`}</section>
  </div>`;
}

export default function JobsScreen({ panel, tick }) {
  linkStyle();
  const base = `/api/panels/${encodeURIComponent(panel.id)}`;
  const jobs = useResource(`${base}/jobs`, tick);
  const [ask, setAsk] = useState(null);
  const [outcome, setOutcome] = useState(null);
  const portal = useResource("/api/panels", 0); // read once: the mode never changes while the portal runs
  // A read-only portal refuses every write, so it offers no button; until the answer arrives none is shown either.
  const writes = new Set(portal.data && !portal.data.read_only ? panel.writes || [] : []);
  const open = (next) => { setOutcome(null); setAsk(next); };
  const actions = writes.has("run-now") ? (job) => html`<button type="button" class="btn" data-test="run-now"
    onClick=${() => open({ title: `Run ${job.name} now?`, path: `${base}/run-now`, body: { job_id: job.job_id },
      command: job.command })}>Run now</button>` : null;
  const repairs = writes.has("repair") ? (run) => html`<button type="button" class="btn" data-test="repair"
    onClick=${() => open({ title: `Repair run ${run.run_id} of ${run.job_name}?`, path: `${base}/repair`,
      body: { run_id: run.run_id }, command: run.repair })}>Repair</button>` : null;
  const done = (answer) => {
    setAsk(null);
    if (!answer) return;
    setOutcome(answer.repair_id !== undefined ? `Repair ${answer.repair_id} of run ${answer.run_id} started.`
      : `Run ${answer.run_id} of job ${answer.job_id} started.`);
    jobs.reload();
  };
  return html`<div>
    ${ask ? html`<${Confirm} ask=${ask} done=${done} key=${ask.path + JSON.stringify(ask.body)} />` : null}
    ${outcome ? html`<p class="card" role="status" data-test="outcome">${outcome}</p>` : null}
    <${ResourceView} resource=${jobs}>${(data) => html`<${JobsView} data=${data} actions=${actions} repairs=${repairs} />`}<//>
  </div>`;
}
