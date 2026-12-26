// The "jobs" screen: chips over one table of the bundle's Databricks jobs and a side detail of the chosen one, with who
// runs it, what it is made of, what it spends and its parameters, the equivalent command, Run now, its recent runs and, for a failure of the last day, Repair and Diagnose.
// Every run state is written as a word with a symbol; colour only repeats it.
import {
  html, useResource, ResourceView, useState, useEffect, useRef, api, PageHead, Card, Split, Table, Chips, Facts,
  CodeBlock, Dialog, Notice, Behind, askedTick, atLeast, plural, pickView, stylesheet,
} from "/static/js/kit.js";

await stylesheet("/static/screens/jobs.css");

export const ownsHead = true;

const RUN = {
  succeeded: ["ok", "✓"], failed: ["critical", "✕"], running: ["running", "↻"],
  canceled: ["unknown", "⊘"], skipped: ["unknown", "–"], "no-run": ["unknown", "?"],
};
const BAR = { succeeded: "fill-ok", failed: "fill-critical", running: "fill-accent" };

export function RunState({ state }) {
  const [tone, symbol] = RUN[state] || ["unknown", "?"];
  return html`<span class=${"state state-" + tone} data-run-state=${state}><span aria-hidden="true">${symbol}</span> ${state}</span>`;
}

const when = (iso) => (iso ? iso.replace("T", " ").replace(/(:\d\d)?\+00:00$/, " UTC") : "—");

// The seconds a finished run took, or null while it has no end.
const took = (run) => (run && run.started && run.ended ? Math.max(0, (Date.parse(run.ended) - Date.parse(run.started)) / 1000) : null);

const duration = (value) => {
  if (value === null) return "—";
  const s = Math.round(value);
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
};

// A date and its time, each kept whole when the column is narrow.
const Stamp = ({ text }) => (/^\d{4}-/.test(text) ? html`<span class="num">${text.slice(0, 10)}</span> <span class="num">${text.slice(11)}</span>` : text);

const nextRun = (schedule) => {
  if (!schedule) return "no schedule";
  if (schedule.paused) return "paused";
  return schedule.next ? when(schedule.next) : schedule.note;
};

const taskCount = ({ count, partial }) => `${partial ? "at least " : ""}${plural(count, "task")}`;

// The compute the tasks name. A task on a warehouse or a pipeline, or with none, names no kind; past the 100 tasks the
// list carries, a kind holds for the ones read only.
function compute({ compute: found, tasks }, { short } = {}) {
  if (!tasks.count) return "no task declared";
  const kind = found.kind || "not named";
  const other = found.other && found.kind ? (short ? " + other" : `, and ${plural(found.other, "task")} naming none`) : "";
  const cut = found.partial && found.kind !== "mixed" ? (short ? " (first 100)" : ", in the first 100 tasks") : "";
  return `${kind}${other}${cut}`;
}

// The DBU of one job from the answer the Costs panel keeps; this screen never starts the billing statements.
function Spend({ stored, jobId }) {
  if (stored === null) return "no Costs panel in this portal";
  const costs = html`<a href="#/costs">Costs</a>`;
  if (stored.error && !stored.data) return html`Costs not read: ${stored.error.message}`;
  const data = stored.data;
  if (!data) return "reading…";
  if (!data.stored) return html`no billing answer kept: open ${costs}`;
  const id = String(jobId);
  const at = html`<span class="note">read ${when(data.generated)}</span>`;
  // a little usage is never rounded to none
  const amount = (n) => (n > 0 && n < 0.05 ? "under 0.1" : n.toLocaleString("en-US", { maximumFractionDigits: 1 }));
  if (Object.hasOwn(data.usage, id)) return html`${amount(data.usage[id])} DBU ${at}`;
  if (!data.job_ids.includes(id)) return html`this job was not in the ${costs} read ${at}`;
  return html`none billed ${at}`;
}

// Who the job runs as: one `jobs.get`, asked when the job is opened.
function RunAs({ read, jobId }) {
  const data = read.data && read.data.job_id === jobId ? read.data : null;
  if (data) return data.run_as || "not in the answer";
  if (!read.error) return "reading…";
  return html`not read: ${read.error.message} <button type="button" class="btn btn-small" data-test="run-as-again"
    onClick=${read.again}>Read again</button>`;
}

function Parameters({ job }) {
  const found = job.parameters;
  return html`<div data-test="parameters"><h3>Parameters</h3>
    ${found.length ? html`<dl class="params">${found.map((p) => html`<div key=${p.name} data-parameter=${p.name}><dt>${p.name}</dt>
      <dd>${p.default === null ? html`<span class="note">hidden: the name looks like a secret</span>`
    : p.default === "" ? html`<span class="note">empty by default</span>` : p.default}</dd></div>`)}</dl>`
    : html`<p class="note">No job parameter declared.</p>`}
    ${job.parameters_partial ? html`<p class="note">Only the first 100 parameters were read.</p>` : null}</div>`;
}

// The recent runs as bars, oldest at the left: the height is the duration, the colour repeats the state its name says.
// A run with no duration (still going, or no end recorded) is a ring off the baseline, so it cannot read as one.
function Bars({ runs }) {
  if (!runs.length) return html`<span class="note">no run</span>`;
  const ordered = [...runs].reverse();
  const longest = Math.max(1, ...ordered.map((r) => took(r) || 0));
  const words = (r) => `${r.state}, ${when(r.started)}${took(r) === null ? "" : `, ${duration(took(r))}`}`;
  return html`<svg class="bars" role="img" width=${ordered.length * 9} height="20"
    aria-label=${`${plural(ordered.length, "recent run")}, oldest first: ${ordered.map((r) => r.state).join(", ")}`}>
    ${ordered.map((r, i) => {
      const tone = BAR[r.state] || "fill-neutral";
      if (took(r) === null) {
        return html`<circle key=${r.run_id} data-no-duration class=${tone} cx=${i * 9 + 3} cy="10" r="2.5"><title>${words(r)}, no duration</title></circle>`;
      }
      const height = Math.round(6 + (14 * took(r)) / longest);
      return html`<rect key=${r.run_id} class=${tone} x=${i * 9} y=${20 - height} width="6"
        height=${height} rx="1"><title>${words(r)}</title></rect>`;
    })}</svg>`;
}

// One write waiting for the person's word: what it does, the exact equivalent command, Confirm and Cancel.
function Confirm({ ask, done }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const cancel = useRef(null);
  const waiting = useRef(false);
  useEffect(() => { cancel.current.focus(); }, []);
  const close = () => { if (!waiting.current) done(null); };
  const go = async () => {
    waiting.current = true;
    setBusy(true);
    setError(null);
    try {
      done(await api(ask.path, { method: "POST", body: ask.body }));
    } catch (failure) {
      waiting.current = false;
      setError(failure.message);
      setBusy(false);
    }
  };
  return html`<${Dialog} title=${ask.title} onClose=${close} test="confirm">
    <p>This starts work in the workspace now. It is the same as running:</p>
    <${CodeBlock} text=${ask.command} data-test="confirm-command" />
    ${error ? html`<p class="ink-critical" role="alert" data-test="confirm-error"><strong>Refused</strong> ${error}</p>` : null}
    <div class="dialog-actions">
      <button type="button" class="btn" ref=${cancel} data-test="confirm-cancel" disabled=${busy} onClick=${close}>Cancel</button>
      <button type="button" class="btn strong" data-test="confirm-go" disabled=${busy} onClick=${go}>${busy ? "Starting…" : "Confirm"}</button>
    </div><//>`;
}

// The failed tasks of one run and the cleaned end of each traceback, read from the workspace on demand.
function Diagnosis({ runId }) {
  const found = useResource(`/api/panels/jobs/diagnose?run_id=${encodeURIComponent(runId)}`, 0);
  return html`<${ResourceView} resource=${found}>${(data) => html`<div class="diagnosis" data-test="diagnosis" data-diagnosis=${data.run_id}>
    <h4>Run ${data.run_id}: ${data.state}${data.message ? ` — ${data.message}` : ""}</h4>
    ${data.failed_tasks.length ? data.failed_tasks.map((t) => html`<div key=${t.task_key} data-task=${t.task_key}>
      <strong>${t.task_key}</strong> <span class="note">${t.result}</span>
      ${t.message ? html`<p>${t.message}</p>` : null}
      ${t.traceback ? html`<pre data-test="traceback">${t.traceback}</pre>` : null}
    </div>`) : html`<p class="note">No failed task found.</p>`}
  </div>`}<//>`;
}

// Every run of `runs` with its state; one that failed in the last day also has Diagnose and Repair.
function Runs({ runs, failures, repair, ...rest }) {
  const [shown, show] = useState(null);
  const failed = new Map(failures.map((f) => [f.run_id, f]));
  if (!runs.length) return html`<p class="note" data-test="no-run">No run in the period the platform keeps.</p>`;
  return html`<ul class="runlist" ...${rest}>${runs.map((run) => {
    const failure = failed.get(run.run_id);
    return html`<li key=${run.run_id} data-run=${run.run_id}>
      <div class="run-line"><${RunState} state=${run.state} />
        <span>${run.url ? html`<a href=${run.url} target="_blank" rel="noopener noreferrer">run ${run.run_id}</a>` : `run ${run.run_id}`}</span>
        <span class="note">${when(run.started)} · ${duration(took(run))}</span></div>
      ${run.message ? html`<p class="note">${run.message}</p>` : null}
      ${failure ? html`<code class="run-command">${failure.repair}</code>
        <div class="page-actions">
          <button type="button" class="btn btn-small" data-test="diagnose" onClick=${() => show(shown === run.run_id ? null : run.run_id)}>${shown === run.run_id ? "Hide" : "Diagnose"}</button>
          ${repair ? html`<button type="button" class="btn btn-small" data-test="repair" onClick=${() => repair(failure)}>Repair</button>` : null}
        </div>` : null}
      ${shown === run.run_id ? html`<${Diagnosis} runId=${run.run_id} />` : null}
    </li>`;
  })}</ul>`;
}

function Detail({ job, failures, runNow, repair, runAs, stored }) {
  const schedule = job.schedule;
  const last = job.runs[0];
  const listed = new Set(job.runs.map((r) => r.run_id));
  const older = failures.filter((f) => !listed.has(f.run_id));
  return html`<${Card} data-test="detail" data-detail=${job.job_id}>
    <div class="detail-head"><span class="note">job ${job.job_id}</span><h2>${job.name}</h2><${RunState} state=${job.last_state} /></div>
    <${Facts} tiles items=${[
      ["Schedule", schedule ? html`<code>${schedule.expression}</code>` : "none"],
      ["Run as", html`<${RunAs} read=${runAs} jobId=${job.job_id} />`, { "data-test": "run-as" }],
      ["Creator", job.creator || "not in the answer", { "data-test": "creator" }],
      ["Next run", nextRun(schedule)],
      ["Tasks", job.tasks.count ? taskCount(job.tasks) : "none declared", { "data-test": "job-tasks" }],
      ["Compute", compute(job), { "data-test": "compute" }],
      ["DBU, last 30 days", html`<${Spend} stored=${stored} jobId=${job.job_id} />`, { "data-test": "dbu" }],
      ["Time zone", schedule ? schedule.timezone : "—"],
      ["Last trigger", (last && last.trigger.replaceAll("_", " ")) || "—"],
    ]} />
    <${Parameters} job=${job} />
    <div><h3>Equivalent command</h3><${CodeBlock} text=${job.command} data-test="command" /></div>
    ${runNow ? html`<button type="button" class="btn strong run-now" data-test="run-now" onClick=${() => runNow(job)}>Run now</button>` : null}
    <div><h3>${job.runs.length > 1 ? `Last ${job.runs.length} runs` : "Last run"}</h3>
      <${Runs} runs=${job.runs} failures=${failures} repair=${repair} data-test="runs" key=${job.job_id} /></div>
    ${older.length ? html`<div><h3>Also failed in the last 24 h</h3>
      <${Runs} runs=${older} failures=${older} repair=${repair} data-test="older-failures" key=${job.job_id} /></div>` : null}<//>`;
}

const FILTERS = [
  ["all", "All", () => true],
  ["failed", "Failed in 24 h", (job, failing) => failing.has(job.job_id)],
  ["running", "Running", (job) => job.last_state === "running"],
  ["scheduled", "Scheduled", (job) => Boolean(job.schedule && !job.schedule.paused)],
  ["paused", "Paused", (job) => Boolean(job.schedule && job.schedule.paused)],
];

// Why a failure of the last day may be missing from what was read.
function Partial({ data }) {
  if (!data.partial) return null;
  const why = [
    data.capped ? `only the first ${data.cap} jobs are listed` : "",
    data.uncovered.length ? `more may have ended behind the newest ${data.runs_read} runs of ${data.uncovered.join(", ")}` : "",
  ].filter(Boolean).join("; ");
  const settle = data.settle.length ? ` A short enough timeout would settle it for ${data.settle.join(", ")}, with none declared.` : "";
  return html`<p class="notice" role="status" data-test="partial">${`Not every run of the last 24 h was read: ${why}. A count is a floor, and a count of none is left out.${settle}`}</p>`;
}

// The address names a job that is not in the list: it says so and no job is chosen. Only digits are repeated.
function NoSuchJob({ data, view }) {
  const named = /^[0-9]{1,20}$/.test(view) ? `Job ${view}` : "The job named in this address";
  const where = data.capped ? `among the first ${data.cap} jobs listed` : "in the list of jobs that was read";
  return html`<p class="notice" role="status" data-test="no-such-job">${`${named} is not ${where}. No job is selected.`}</p>`;
}

function Jobs({ data, view, filter, setFilter, job, pick, rows, runNow, repair, runAs, stored }) {
  const failing = new Set(data.failures.map((f) => f.job_id));
  const columns = [
    { key: "name", label: "Job", className: "col-job", render: (j) => html`${j.name}<span class="sub">job ${j.job_id} · ${taskCount(j.tasks)}</span>` },
    { key: "last", label: "Last run", render: (j) => html`<${RunState} state=${j.last_state} />` },
    { key: "runs", label: "Recent runs", render: (j) => html`<${Bars} runs=${j.runs} />` },
    { key: "duration", label: "Last duration", className: "num", render: (j) => duration(took(j.runs[0])) },
    { key: "next", label: "Next run", render: (j) => html`<span data-test="next-run"><${Stamp} text=${nextRun(j.schedule)} /></span>` },
    { key: "compute", label: "Compute", className: "col-compute", render: (j) => compute(j, { short: true }) },
  ];
  const missing = view && !data.jobs.some((j) => j.key === view) ? html`<${NoSuchJob} data=${data} view=${view} />` : null;
  if (!data.jobs.length) return html`${missing}<${Card}><p class="note" data-test="no-jobs">No job found for this bundle.</p><//>`;
  const floor = (id) => (id === "failed" ? data.partial : data.capped);
  const none = filter === "failed" && data.partial ? "No failure among the runs that were read."
    : `No ${data.capped ? "listed " : ""}job matches this filter.`;
  return html`
    ${missing}
    <${Partial} data=${data} />
    <${Chips} label="Filter jobs" data-test="filter" value=${filter} onPick=${setFilter}
      options=${FILTERS.map(([id, text, keep]) => [id, text, atLeast(data.jobs.filter((j) => keep(j, failing)).length, floor(id)) ?? undefined])} />
    <${Split} label="Selected job" detail=${job ? html`<${Detail} job=${job} runNow=${runNow} repair=${repair}
      runAs=${runAs} stored=${stored} failures=${data.failures.filter((f) => f.job_id === job.job_id)} />` : null}>
      <${Card} flush>
        <${Table} data-test="jobs-table" caption="Jobs" columns=${columns} rows=${rows} rowKey=${(j) => j.job_id}
          selected=${job && job.job_id} onPick=${pick} empty=${none}
          rowProps=${(j) => ({ "data-job": j.job_id })}
          foot="Recent runs, oldest first: a bar's height is the duration, colour is the state, a ring is a run with no duration. Among the failures of the last 24 h, an older run repaired later is not covered." />
      <//>
    <//>`;
}

function Lead({ data, readOnly }) {
  return html`${data.capped ? "The first " : ""}${plural(data.jobs.length, "job")}${data.bundle ? html` of bundle <strong data-test="bundle">${data.bundle}</strong>`
    : html` <span data-test="bundle">(no bundle name in databricks.yml: every job the profile sees)</span>`}, read from the
    Jobs API with profile <strong data-test="profile">${data.profile}</strong>.
    ${readOnly ? " This portal is read-only." : " A write shows the equivalent command before it runs."}`;
}

export default function JobsScreen({ panel, view, tick }) {
  const base = `/api/panels/${encodeURIComponent(panel.id)}`;
  const jobs = useResource(`${base}/jobs`, tick);
  const [ask, setAsk] = useState(null);
  const [outcome, setOutcome] = useState(null);
  const [filter, setFilter] = useState("all");
  const portal = useResource("/api/panels", 0); // read once: the mode never changes while the portal runs
  // A read-only portal refuses every write, so it offers no button; until the answer arrives none is shown either.
  const writes = new Set(portal.data && !portal.data.read_only ? panel.writes || [] : []);
  const open = (next) => { setOutcome(null); setAsk(next); };
  const runNow = writes.has("run-now") ? (job) => open({ title: `Run ${job.name} now?`, path: `${base}/run-now`,
    body: { job_id: job.job_id }, command: job.command }) : null;
  const repair = writes.has("repair") ? (run) => open({ title: `Repair run ${run.run_id} of ${run.job_name}?`,
    path: `${base}/repair`, body: { run_id: run.run_id }, command: run.repair }) : null;
  const done = (answer) => {
    setAsk(null);
    if (!answer) return;
    setOutcome({ kind: "ok", test: "outcome", text: answer.repair_id !== undefined
      ? `Repair ${answer.repair_id} of run ${answer.run_id} started.` : `Run ${answer.run_id} of job ${answer.job_id} started.` });
    jobs.reload();
  };

  const data = jobs.data;
  const failing = new Set(data ? data.failures.map((f) => f.job_id) : []);
  const keep = FILTERS.find(([id]) => id === filter)[2];
  const rows = data ? data.jobs.filter((j) => keep(j, failing)) : [];
  // The job the address names, or none when it is not listed; with no name, the first with a failure of the last day,
  // else the first.
  const job = view ? data && data.jobs.find((j) => j.key === view) : rows.find((j) => failing.has(j.job_id)) || rows[0];
  const pick = (id) => pickView(panel.id, data.jobs.find((j) => j.job_id === id).key);
  // A filter that leaves the named job out lets go of its name, so the detail follows the list.
  const choose = (next) => {
    const kept = FILTERS.find(([id]) => id === next)[2];
    if (view && job && !kept(job, failing)) pickView(panel.id, "");
    setFilter(next);
  };

  // Asked for when a job is opened and on a person's "Read again", never by the periodic refresh.
  const runAs = useResource(job ? `${base}/job?job_id=${job.job_id}` : null, askedTick());
  // The kept answer of the Costs panel: this read reaches no warehouse.
  const hasCosts = Boolean(portal.data && portal.data.panels.some((p) => p.id === "costs"));
  const kept = useResource(hasCosts ? "/api/panels/costs/stored" : null, tick);
  const stored = portal.data && !hasCosts ? null : kept;

  return html`<div class="jobs stack" data-test="jobs">
    <${PageHead} panel=${panel} view=${view} lead=${data ? html`<${Lead} data=${data} readOnly=${Boolean(portal.data && portal.data.read_only)} />` : ""}
      actions=${runNow && job ? html`<button type="button" class="btn primary" data-test="run-selected" title=${`Run ${job.name}`}
        onClick=${() => runNow(job)}>Run selected job</button>` : null} />
    <${Notice} notice=${outcome} onClose=${() => setOutcome(null)} />
    <${Behind} resources=${[jobs, runAs, kept]} />
    <${ResourceView} resource=${jobs}>${(found) => html`<${Jobs} data=${found} view=${view} filter=${filter} setFilter=${choose}
      job=${job} pick=${pick} rows=${rows} runNow=${runNow} repair=${repair} runAs=${runAs} stored=${stored} />`}<//>
    ${ask ? html`<${Confirm} ask=${ask} done=${done} key=${ask.path + JSON.stringify(ask.body)} />` : null}
  </div>`;
}
