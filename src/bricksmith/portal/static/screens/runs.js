// The "runs" screen: the run history, the chosen run's progress, a filterable task table and the plan-versus-actual
// timeline (ECharts) with the critical path. Status is always a word and a symbol; the critical path is marked "◆" and
// listed in text, so nothing depends on colour.
import { html, useResource, ResourceView, useState, useEffect, useRef } from "/static/js/kit.js";

const TONE = {
  succeeded: ["ok", "✓"], failed: ["critical", "✕"], running: ["running", "↻"], blocked: ["attention", "⛔"],
  pending: ["unknown", "…"], skipped: ["unknown", "–"], "not-run": ["unknown", "○"],
};
const TASK_STATES = ["succeeded", "failed", "running", "blocked", "pending", "skipped", "not-run"];

const STYLE = `
.runs table { width: 100%; border-collapse: collapse; font-size: var(--text-sm); }
.runs th, .runs td { text-align: left; padding: var(--space-xs) var(--space-sm); border-bottom: 1px solid var(--border); }
.runs th { color: var(--muted); font-weight: 600; }
.runs .bar { height: 10px; background: var(--surface-2); border-radius: var(--radius-full); overflow: hidden; }
.runs .bar span { display: block; height: 100%; background: var(--primary); }
.runs .filters { display: flex; gap: var(--space-sm); flex-wrap: wrap; align-items: center; margin-bottom: var(--space-sm); }
.runs .chart { width: 100%; min-height: 240px; }
.runs .note { color: var(--muted); font-size: var(--text-sm); }
.runs section + section { margin-top: var(--space-md); }
.runs .counts { display: flex; gap: var(--space-md); flex-wrap: wrap; }
`;

export function TaskState({ state }) {
  const [tone, symbol] = TONE[state] || ["unknown", "?"];
  return html`<span class=${"state state-" + tone} data-task-state=${state}><span aria-hidden="true">${symbol}</span> ${state}</span>`;
}

const seconds = (value) => {
  if (value === null || value === undefined) return "—";
  const s = Math.round(value);
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
};

const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

// The option of the timeline: one row per task, the planned interval outlined and the actual one filled.
function timelineOption(run) {
  const tasks = run.trace.tasks;
  const critical = new Set(run.critical_path);
  const names = tasks.map((t) => (critical.has(t.id) ? "◆ " : "") + t.id);
  const now = run.elapsed ?? 0;
  const tone = { succeeded: css("--ok-fg"), failed: css("--critical-fg"), running: css("--running-fg"),
    blocked: css("--attention-fg") };
  const planned = tasks.map((t, i) => [i, t.planned_start, t.planned_start + t.planned_seconds, t.id]);
  const actual = tasks.filter((t) => t.actual_start !== null)
    .map((t) => [tasks.indexOf(t), t.actual_start, t.actual_end ?? Math.max(now, t.actual_start), t.id, t.state]);
  const bar = (inset, filled) => (params, api) => {
    const row = api.value(0);
    const from = api.coord([api.value(1), row]);
    const to = api.coord([api.value(2), row]);
    const height = api.size([0, 1])[1];
    const top = from[1] - height / 2 + height * inset;
    const shape = { x: from[0], y: top, width: Math.max(2, to[0] - from[0]), height: height * (1 - 2 * inset) };
    const state = filled ? api.value(4) : "";
    const color = tone[state] || css("--muted");
    return { type: "rect", shape, style: filled ? { fill: color, stroke: color }
      : { fill: "transparent", stroke: css("--text"), lineWidth: 1, lineDash: [4, 3] } };
  };
  return {
    animation: false,
    textStyle: { fontFamily: css("--font") },
    grid: { left: 140, right: 24, top: 36, bottom: 40 },
    legend: { data: ["Planned", "Actual"], top: 4, textStyle: { color: css("--text") } },
    tooltip: { formatter: (p) => `${p.seriesName} · ${p.value[3]}<br>${seconds(p.value[1])} → ${seconds(p.value[2])}` +
      (p.value[4] ? ` · ${p.value[4]}` : "") },
    xAxis: { type: "value", name: "seconds from start", nameLocation: "middle", nameGap: 26, min: 0,
      axisLabel: { color: css("--muted"), formatter: (v) => seconds(v) }, splitLine: { lineStyle: { color: css("--border") } } },
    yAxis: { type: "category", data: names, inverse: true, axisLabel: { color: css("--text") } },
    series: [
      { name: "Planned", type: "custom", renderItem: bar(0.1, false), encode: { x: [1, 2], y: 0 }, data: planned },
      { name: "Actual", type: "custom", renderItem: bar(0.3, true), encode: { x: [1, 2], y: 0 }, data: actual },
    ],
  };
}

function Timeline({ run }) {
  const host = useRef(null);
  const chart = useRef(null);
  useEffect(() => {
    if (!host.current || !window.echarts) return undefined;
    chart.current = window.echarts.init(host.current, null, { renderer: "canvas" });
    const observer = new ResizeObserver(() => chart.current && chart.current.resize());
    observer.observe(host.current);
    return () => { observer.disconnect(); chart.current.dispose(); chart.current = null; };
  }, []);
  useEffect(() => { if (chart.current) chart.current.setOption(timelineOption(run), true); }, [run]);
  const rows = Math.max(4, run.trace.tasks.length);
  const label = `Timeline of run ${run.run_id}: ${run.trace.tasks.length} tasks, planned outlined and actual filled; ` +
    `critical path ${run.critical_path.join(" then ") || "none"}.`;
  if (!window.echarts) return html`<p class="note" data-test="no-chart">The chart library did not load; the table below has every task.</p>`;
  return html`<div ref=${host} class="chart" data-test="timeline" role="img" aria-label=${label}
    style=${`height: ${80 + rows * 28}px`}></div>`;
}

function Progress({ run }) {
  const p = run.progress;
  const share = p.total ? Math.round((100 * p.done) / p.total) : 0;
  return html`<div data-test="progress">
    <p><strong data-test="done">${p.done}/${p.total}</strong> tasks done (${share}%) · <${TaskState} state=${run.state} />
      ${run.elapsed !== null ? html` · ${seconds(run.elapsed)} since start` : null}</p>
    <div class="bar" role="progressbar" aria-valuemin="0" aria-valuemax=${p.total} aria-valuenow=${p.done}
      aria-label="Tasks done"><span style=${`width: ${share}%`}></span></div>
    <p class="counts"><span data-test="failed">failed: ${p.failed}</span><span data-test="blocked">blocked: ${p.blocked}</span>
      <span>running: ${p.running}</span><span>pending: ${p.pending}</span></p>
    ${run.stuck.length ? html`<p data-test="stuck"><strong>Stuck:</strong> ${run.stuck.map((s) =>
      `${s.task_id} (${seconds(s.running_seconds)}, expected ${seconds(s.expected_seconds)})`).join(", ")}</p>` : null}
  </div>`;
}

function TaskTable({ run }) {
  const [state, setState] = useState("");
  const [text, setText] = useState("");
  const critical = new Set(run.critical_path);
  const rows = run.trace.tasks.filter((t) => (!state || t.state === state)
    && (!text || (t.id + " " + t.lane).toLowerCase().includes(text.toLowerCase())));
  return html`<div>
    <div class="filters">
      <label>State <select data-test="state-filter" value=${state} onChange=${(e) => setState(e.target.value)}>
        <option value="">all</option>${TASK_STATES.map((s) => html`<option value=${s}>${s}</option>`)}</select></label>
      <label>Task <input type="search" data-test="text-filter" placeholder="id or lane" value=${text}
        onInput=${(e) => setText(e.target.value)} /></label>
      <span class="note" data-test="shown">${rows.length} of ${run.trace.tasks.length} tasks</span>
    </div>
    <table data-test="tasks"><thead><tr><th>Task</th><th>Lane</th><th>State</th><th>Planned</th><th>Actual</th><th>Late</th><th>Attempts</th><th>Blocks</th><th>Error</th></tr></thead>
      <tbody>${rows.map((t) => html`<tr data-task=${t.id}>
        <td>${critical.has(t.id) ? html`<span title="on the critical path">◆ </span>` : null}${t.id}</td>
        <td>${t.lane || "—"}</td><td><${TaskState} state=${t.state} /></td>
        <td>${seconds(t.planned_start)} + ${seconds(t.planned_seconds)}</td>
        <td>${t.actual_start === null ? "—" : `${seconds(t.actual_start)} → ${t.actual_end === null ? "now" : seconds(t.actual_end)}`}</td>
        <td>${t.actual_start === null ? "—" : seconds(t.actual_start - t.planned_start)}</td>
        <td>${t.attempts}</td><td>${(run.blocks[t.id] || []).join(", ") || "—"}</td><td>${t.error || "—"}</td>
      </tr>`)}</tbody></table>
  </div>`;
}

function RunDetail({ panel, runId, tick }) {
  const path = `/api/panels/${encodeURIComponent(panel.id)}/run` + (runId ? `?run_id=${encodeURIComponent(runId)}` : "");
  const run = useResource(path, tick);
  return html`<${ResourceView} resource=${run}>${(data) => html`
    <section class="card"><h2>Run <span data-test="run-id">${data.run_id}</span></h2>
      <p class="note">From ${data.origin} · started ${data.started || "—"}</p><${Progress} run=${data} /></section>
    <section class="card"><h2>Plan versus actual</h2>
      <p data-test="critical-path"><strong>◆ Critical path:</strong> ${data.critical_path.join(" → ") || "none"}</p>
      <${Timeline} run=${data} /></section>
    <section class="card"><h2>Tasks</h2><${TaskTable} run=${data} /></section>`}<//>`;
}

export default function RunsScreen({ panel, view, tick }) {
  const history = useResource(`/api/panels/${encodeURIComponent(panel.id)}/runs`, tick);
  const [chosen, setChosen] = useState(view || "");
  useEffect(() => { setChosen(view || ""); }, [view]);
  return html`<div class="runs" data-test="runs"><style>${STYLE}</style>
    <${ResourceView} resource=${history} isEmpty=${(d) => !d.runs.length && !d.problems.length}
      empty="No run recorded yet: pass a RunLogSink as the runner's events, or write a trace file.">${(data) => html`
      <section class="card">
        <label>Run <select data-test="run-picker" value=${chosen} onChange=${(e) => { location.hash = "#/" + panel.id + (e.target.value ? "/" + e.target.value : ""); }}>
          <option value="">latest</option>
          ${data.runs.map((r) => html`<option value=${r.run_id}>${r.run_id} · ${r.state} · ${r.progress.done}/${r.progress.total} · ${r.origin}</option>`)}
        </select></label>
        ${data.problems.length ? html`<ul data-test="problems">${data.problems.map((p) => html`<li>${p.file}: ${p.error}</li>`)}</ul>` : null}
      </section>
      ${data.runs.length ? html`<${RunDetail} panel=${panel} runId=${chosen} tick=${tick} />` : null}`}<//>
  </div>`;
}
