// The "runs" screen: a run of the history, one key figure per task state, the timeline in two views (one lane per
// worker, and the plan against the actual run, drawn by ECharts) with the critical path, and a filterable task table
// beside the chosen task's detail. Status is always a word and a symbol; the critical path is marked "◆" and listed in
// text, so nothing depends on colour.
import {
  html, api, isAsked, readAgain, useResource, ResourceView, useState, useEffect, useRef, PageHead, Card, Split, KpiRow, Kpi, Table, Facts,
  Select, Segmented, SearchField, DecisionStrip, Legend, Behind, atLeast, plural, stylesheet,
} from "/static/js/kit.js";

await stylesheet("/static/screens/runs.css");

export const ownsHead = true;

const TONE = {
  succeeded: ["ok", "✓"], failed: ["critical", "✕"], running: ["running", "↻"], blocked: ["attention", "■"],
  pending: ["unknown", "…"], skipped: ["unknown", "–"], "not-run": ["unknown", "○"],
};
const TASK_STATES = ["pending", "running", "succeeded", "skipped", "failed", "blocked", "not-run"];
const WORDS = {
  pending: "Pending", running: "Running", succeeded: "Succeeded", skipped: "Skipped", failed: "Failed",
  blocked: "Blocked", "not-run": "Not run",
};
// The fill of a task's bar: the kit's class in the legend, the same token on the canvas.
const FILL = { succeeded: "fill-ok", failed: "fill-critical", running: "fill-accent", blocked: "fill-attention" };
const LANE_FILL = { ...FILL, "taken-over": "fill-outline", "claimed-again": "fill-outline", "given-up": "fill-outline", "no-end": "fill-outline" };
// The words of the states only a lane has: the end of the task there is not in the log.
const LANE_WORDS = {
  "taken-over": "taken over by another worker; when it stopped is not recorded",
  "claimed-again": "started again by the same worker; when the first attempt stopped is not recorded",
  "given-up": "given up by the queue; when its worker stopped is not recorded",
  "no-end": "no end in the log; drawn to the end of the run",
};
const INK = { succeeded: "ok", failed: "critical", blocked: "attention" };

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

// The label of a tick on an axis of this many seconds: one decimal while the ticks may be under a second apart, so that
// no two of them read the same.
const tick = (value, length) => (length < 6 ? `${value.toFixed(1)}s` : seconds(value));

const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

// The option of the timeline: one row per task, the planned interval outlined and the actual one filled.
function timelineOption(run) {
  const tasks = run.trace.tasks;
  const critical = new Set(run.critical_path || []);
  const names = tasks.map((t) => (critical.has(t.id) ? "◆ " : "") + t.id);
  const now = run.elapsed ?? 0;
  // the tokens behind FILL, which the canvas cannot read from a class
  const tone = { succeeded: css("--fill-ok"), failed: css("--fill-critical"), running: css("--primary"),
    blocked: css("--fill-attention") };
  // a plan that is not known has no starts: the outline then begins where the task did, and shows the length alone
  const from = (t) => (run.critical_path ? t.planned_start : t.actual_start);
  const planned = tasks.map((t, i) => [i, from(t), from(t) + t.planned_seconds, t.id]).filter((row) => row[1] !== null);
  const actual = tasks.filter((t) => t.actual_start !== null)
    .map((t) => [tasks.indexOf(t), t.actual_start, t.actual_end ?? Math.max(now, t.actual_start), t.id, t.state]);
  const length = Math.max(0, ...planned.map((row) => row[2]), ...actual.map((row) => row[2]));
  const bar = (inset, filled) => (params, api) => {
    const row = api.value(0);
    const from = api.coord([api.value(1), row]);
    const to = api.coord([api.value(2), row]);
    const height = api.size([0, 1])[1];
    const top = from[1] - height / 2 + height * inset;
    const shape = { x: from[0], y: top, width: Math.max(2, to[0] - from[0]), height: height * (1 - 2 * inset) };
    const state = filled ? api.value(4) : "";
    const color = tone[state] || css("--control");
    return { type: "rect", shape, style: filled ? { fill: color, stroke: color }
      : { fill: "transparent", stroke: css("--text"), lineWidth: 1, lineDash: [4, 3] } };
  };
  return {
    animation: false,
    textStyle: { fontFamily: css("--font") },
    grid: { left: 140, right: 64, top: 12, bottom: 40 },
    tooltip: { formatter: (p) => `${p.seriesName} · ${p.value[3]}<br>${seconds(p.value[1])} → ${seconds(p.value[2])}` +
      (p.value[4] ? ` · ${p.value[4]}` : "") },
    xAxis: { type: "value", name: "time from start", nameLocation: "middle", nameGap: 26, nameTextStyle: { color: css("--muted") }, min: 0,
      minInterval: 0.1, axisLabel: { color: css("--muted"), formatter: (v) => tick(v, length) }, splitLine: { lineStyle: { color: css("--border") } } },
    yAxis: { type: "category", data: names, inverse: true, axisLabel: { color: css("--text"), width: 220, overflow: "truncate" } },
    series: [
      { name: "Planned", type: "custom", renderItem: bar(0.1, false), encode: { x: [1, 2], y: 0 }, data: planned,
        itemStyle: { color: "transparent", borderColor: css("--text"), borderType: "dashed", borderWidth: 1 } },
      { name: "Actual", type: "custom", renderItem: bar(0.3, true), encode: { x: [1, 2], y: 0 }, data: actual,
        itemStyle: { color: css("--muted") } },
    ],
  };
}

function Timeline({ run }) {
  const host = useRef(null);
  const chart = useRef(null);
  const drawn = useRef(run);
  drawn.current = run;
  useEffect(() => {
    if (!host.current || !window.echarts) return undefined;
    chart.current = window.echarts.init(host.current, null, { renderer: "canvas" });
    const observer = new ResizeObserver(() => chart.current && chart.current.resize());
    observer.observe(host.current);
    // the chart's colours are read from the tokens when it is drawn, so a change of theme draws it again
    const theme = new MutationObserver(() => chart.current && drawn.current && chart.current.setOption(timelineOption(drawn.current), true));
    theme.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => { theme.disconnect(); observer.disconnect(); chart.current.dispose(); chart.current = null; };
  }, []);
  useEffect(() => {
    if (!chart.current) return;
    host.current.style.height = `${80 + Math.max(4, run.trace.tasks.length) * 28}px`;
    chart.current.resize();
    chart.current.setOption(timelineOption(run), true);
  }, [run]);
  const label = `Timeline of run ${run.run_id}: ${run.trace.tasks.length} tasks, planned outlined and actual filled; ` +
    `${run.trace.tasks.map((t) => `${t.id} ${t.state}`).join(", ")}; critical path ${run.critical_path ? run.critical_path.join(" then ") || "none" : "not known"}.`;
  if (!window.echarts) return html`<p class="note" data-test="no-chart">The chart library did not load; the table below has every task.</p>`;
  return html`<div ref=${host} class="chart" data-test="timeline" role="img" aria-label=${label}></div>`;
}

// How a run's time is divided on the axis of the worker view.
const TICKS = [0, 1, 2, 3, 4, 5, 6];

// One lane per process that ran a task: its class, its tasks in order and its idle time between them.
function Lanes({ run }) {
  const { rows, unplaced, untimed } = run.lanes;
  const end = Math.max(1, run.elapsed ?? 0, ...rows.flatMap((lane) => lane.tasks.map((t) => t.end)));
  const said = (t) => `${t.id} ${t.state.replace("-", " ")}, ${seconds(t.start)} to ${t.state === "running" ? "now" : seconds(t.end)}`;
  return html`<div class="lanes" data-test="lanes">
    <div class="lane-row lane-axis" aria-hidden="true"><span></span>
      <span class="lane-ticks">${TICKS.map((n) => html`<span>${n === 6 && run.state === "running" ? "now" : tick((end * n) / 6, end)}</span>`)}</span>
      <span class="lane-idle">Idle between tasks</span></div>
    ${rows.map((lane) => html`<div class="lane-row" key=${lane.process} data-lane=${lane.process}>
      <span class="lane-name"><strong title=${lane.process}>${lane.process}</strong><span class="note" data-test="lane-class">${lane.worker_class || "class not recorded"}</span></span>
      <svg class="lane" role="img" width="100%" height=${lane.tracks * 26} aria-label=${`${lane.process}: ${lane.tasks.map(said).join("; ")}`}>
        <rect class="lane-bed" width="100%" height=${lane.tracks * 26} rx="4" />
        ${lane.tasks.map((t) => html`<rect class=${`lane-task ${LANE_FILL[t.state] || "fill-neutral"}`} data-lane-task=${t.id} data-state=${t.state}
          x=${`${(t.start / end) * 100}%`} y=${t.track * 26 + 3} width=${`${Math.max(0.3, ((t.end - t.start) / end) * 100)}%`} height="20" rx="3"><title>${said(t)}</title></rect>`)}</svg>
      <span class="lane-idle"><span class="sr-only">Idle between tasks: </span><span data-test="idle">${idleWords(lane, unplaced + untimed)}</span></span></div>`)}
  </div>`;
}

// Why a run has no view by worker.
function noLanes(run) {
  if (run.origin !== "run log") return "A trace file does not name the worker of a task, so there is no view by worker.";
  if (run.lanes.untimed) return "The log names a worker and no time that can be read for its tasks, so there is no view by worker.";
  return run.lanes.unplaced ? "The log does not name the worker of any task of this run, so there is no view by worker."
    : "No task of this run has started, so there is no view by worker.";
}

// The timeline of the run: by worker when the log names them, or the plan against what happened.
function TimelineCard({ run, looking }) {
  const [picked, setPicked] = useState("");
  const { rows, unplaced, untimed } = run.lanes;
  const byWorker = rows.length > 0 && picked !== "plan";
  const states = byWorker ? rows.flatMap((lane) => lane.tasks.map((t) => t.state))
    : run.trace.tasks.filter((t) => t.actual_start !== null).map((t) => t.state);
  const drawn = [...TASK_STATES, ...Object.keys(LANE_WORDS)].filter((state) => states.includes(state)).map((state) => [LANE_FILL[state] || "fill-neutral",
    LANE_WORDS[state] || WORDS[state].toLowerCase()]);
  const outline = ["fill-outline", run.critical_path ? "planned" : "planned duration, from the actual start"];
  return html`<${Card} title=${byWorker ? "Workers" : "Plan versus actual"} data-test="timeline-card"
      actions=${rows.length ? html`<${Segmented} label="Timeline view" data-test="timeline-view" value=${byWorker ? "lanes" : "plan"} onPick=${setPicked}
        options=${[["lanes", "By worker"], ["plan", "Against the plan"]]} />` : null}>
      <div class="path"><p class="note" data-test="critical-path">${pathWords(run, looking)}</p>
        ${run.plan.state === "unlooked" && !(looking.run === run.run_id && looking.busy)
          ? html`<button type="button" class="btn btn-small" data-test="look-again" onClick=${readAgain}>Read again</button>` : null}</div>
      ${byWorker ? html`<${Lanes} run=${run} />` : html`<${Timeline} run=${run} />`}
      <${Legend} data-test="timeline-legend" items=${byWorker ? drawn : [outline, ...drawn]} />
      ${rows.length ? null : html`<p class="note" data-test="no-lanes">${noLanes(run)}</p>`}
      ${byWorker && unplaced ? html`<p class="note" data-test="unplaced">${plural(unplaced, "task")} started with no worker in the log, so not every task is on a lane.</p>` : null}
      ${byWorker && untimed ? html`<p class="note" data-test="untimed">${plural(untimed, "task")} ${untimed === 1 ? "has" : "have"} a time in the log that cannot be read, so not every task is whole on a lane.</p>` : null}<//>`;
}

// The idle time of a lane: a ceiling when a task that is on no lane may have run in it, a floor when one has no known end.
function idleWords(lane, unplaced) {
  const lost = lane.tasks.some((t) => t.state in LANE_WORDS);
  if (lost && (unplaced || !lane.idle)) return "not known";
  return `${lost ? "at least " : unplaced && lane.idle ? "at most " : ""}${seconds(lane.idle)}`;
}

// How long a task ran, or has been running in a run that is still going.
function ran(task, run) {
  if (task.actual_start === null) return null;
  if (task.actual_end !== null) return task.actual_end - task.actual_start;
  return task.state === "running" && run.elapsed !== null ? Math.max(0, run.elapsed - task.actual_start) : null;
}

// How long a task ran, in words: at most that long when the queue gave it up, since its worker may have stopped before.
function ranWords(task, run) {
  const lost = run.lanes.rows.some((lane) => lane.tasks.some((t) => t.id === task.id && t.state === "given-up"));
  const took = ran(task, run);
  return lost && took !== null ? `at most ${seconds(took)}` : seconds(took);
}

const delay = (task) => {
  if (task.actual_start === null || task.planned_start === null) return "—";
  const late = task.actual_start - task.planned_start;
  return `${late < 0 ? "−" : "+"}${seconds(Math.abs(late))}`;
};

// What the screen says of the critical path: the path, that its plan is being read, or why it is not known.
function pathWords(run, looking) {
  if (run.critical_path) return `◆ Critical path: ${run.critical_path.join(" → ") || "none"}`;
  if (run.plan.state !== "unlooked") return `Critical path and planned starts not known: ${run.plan.reason}.`;
  if (looking.run === run.run_id && looking.error) return `Critical path and planned starts not known: the local plan could not be read (${looking.error.message})`;
  if (looking.run === run.run_id && looking.busy) return "Critical path: reading the local plan…";
  return "Critical path and planned starts not known: the periodic refresh does not look for the plan of a run.";
}

// A task ran when it succeeded or failed; the others are named by their own state, never counted as run.
const NOT_RUN_YET = ["running", "failed", "blocked", "pending", "skipped", "not-run"];
const named = (states) => states.filter(([, n]) => n).map(([state, n]) => ` · ${n} ${state.replace("-", " ")}`).join("");

// The tasks in one state; a running run's pending ones include those it announced and the log does not name yet.
const countOf = (run, state) => run.trace.tasks.filter((t) => t.state === state).length + (state === "pending" ? run.unlogged : 0);

function Summary({ run }) {
  const count = (state) => countOf(run, state);
  return html`<span data-test="progress"><${TaskState} state=${run.state} /> <strong data-test="done">${count("succeeded") + count("failed")} of ${run.progress.total}</strong> tasks ran${named(NOT_RUN_YET.map((s) => [s, count(s)]))}${
    run.elapsed === null ? "" : html` · <span data-test="elapsed">${run.state === "running" ? `${seconds(run.elapsed)} since start` : `took ${seconds(run.elapsed)}`}</span>`}${" "}
    · from ${run.origin} · started ${run.started ? run.started.replace("T", " ").replace(/(\.\d+)?\+00:00$/, " UTC") : "—"}</span>`;
}

// Where a task's planned duration comes from.
const ORIGIN = {
  history: "its last earlier success", run: "its own time in this run: it has no earlier success", file: "the trace file",
  default: "the default of one minute: nobody has measured it", skip: "the plan skips this task",
};

// A task's weight or worker class as its plan declares it, or why it is not known.
function sizeOf(run, task, name) {
  if (run.origin !== "run log") return "not in a trace file";
  const size = run.sizes[task.id];
  if (!size) return "not known: the plan of this run is not";
  return size[name] === null ? "not valid in the task's ops" : size[name];
}

// What is left of the critical path of a running run, by the plan and the clock.
function leftWords(run) {
  const left = run.remaining;
  if (!left) return "critical path left: not known";
  const stopped = left.stopped ? ` · ${plural(left.stopped, "task")} behind a failure will not run` : "";
  if (!left.seconds) {
    return (left.at_least ? `critical path left: not known, ${left.overrun.join(", ")} ${left.overrun.length === 1 ? "is" : "are"} past the planned duration`
      : "nothing left on the critical path") + stopped;
  }
  const guessed = left.defaults ? ` · ${left.defaults} of its ${plural(left.tasks.length, "task")} at the default of one minute` : "";
  return `critical path left: ${left.at_least ? "at least " : ""}${seconds(left.seconds)}${guessed}${stopped}`;
}

// Whether the log may have lost a line about the task.
const lossy = (run, task) => (run.attempts_at_least || []).includes(task.id);

// A task's attempts over all its claims: a floor when the log may have lost one, null when it then holds none.
const attempts = (run, task) => atLeast(task.attempts, lossy(run, task));

// A figure that is not known: a dash and why.
const gap = (why) => html`— <span class="note">${why}</span>`;
const LOST = "the log may be missing lines";

// When the task started, or why the log does not say; a dash alone is a task that never started.
function startOf(run, task) {
  if (task.actual_start !== null) return `${seconds(task.actual_start)} after the run`;
  if (lossy(run, task)) return gap(LOST);
  return run.origin === "run log" && task.attempts ? gap("a time in the log cannot be read") : "—";
}

// Task ids from the plan's edges; without the plan the log only shows the ones a failure left behind.
function fromEdges(run, ids) {
  if (run.critical_path) return ids.join(", ") || "—";
  return atLeast(ids.join(", "), true) ?? "not known";
}

// The class of the worker that held a task, which is the worker's own and not the one the task declares.
function ranOn(run, task) {
  if (run.origin !== "run log") return "not in a trace file";
  const classes = run.ran_on[task.id];
  if (classes) return classes.join(" or ");
  // "—" says the task never started, which only a log whose attempt count is exact can show
  const never = task.actual_start === null && attempts(run, task) === 0;
  return never ? "—" : "not known";
}

// The weight and the class a task declares, in one cell of the table.
function sizeCell(run, task) {
  const size = run.sizes[task.id];
  return size ? `${size.worker_class ?? "not valid"} · ${size.weight ?? "not valid"}` : "not known";
}

function TaskDetail({ run, task }) {
  const releases = run.trace.tasks.filter((t) => t.depends_on.includes(task.id)).map((t) => t.id);
  const stopped = run.blocks[task.id];
  return html`<${Card} data-test="task-detail">
    <div class="detail-head">${task.lane ? html`<span class="note">${task.lane}</span>` : null}<h2>${task.id}</h2><${TaskState} state=${task.state} /></div>
    <${Facts} tiles items=${[
      ["Planned start", task.planned_start === null ? "not known" : `${seconds(task.planned_start)} after the run`],
      ["Planned duration", seconds(task.planned_seconds)],
      ["Actual start", startOf(run, task), { "data-test": "actual-start" }],
      ["Actual duration", `${ranWords(task, run)}${ran(task, run) !== null && task.actual_end === null ? " so far" : ""}`],
    ]} />
    <${Facts} items=${[
      ["Planned from", ORIGIN[task.planned_from] || "not recorded", { "data-test": "planned-from" }],
      ["Weight", sizeOf(run, task, "weight"), { "data-test": "weight" }],
      ["Worker class", sizeOf(run, task, "worker_class"), { "data-test": "worker-class" }],
      ["Ran on class", ranOn(run, task), { "data-test": "ran-on" }],
      ["Attempts", attempts(run, task) ?? gap(LOST), { "data-test": "attempts" }],
      ["Depends on", fromEdges(run, task.depends_on), { "data-test": "depends" }],
      ["Releases", fromEdges(run, releases), { "data-test": "releases" }],
      stopped ? ["Stopped downstream", atLeast(stopped.join(", "), run.incomplete), { "data-test": "stopped" }] : null,
    ]} />
    ${task.error ? html`<div><h3>Error</h3><pre class="error-text" data-test="task-error">${task.error}</pre></div>` : null}<//>`;
}

function Tasks({ run }) {
  const [state, setState] = useState("");
  const [text, setText] = useState("");
  const [picked, setPicked] = useState(null);
  const critical = new Set(run.critical_path || []);
  const tasks = run.trace.tasks;
  const rows = tasks.filter((t) => (!state || t.state === state)
    && (!text || (t.id + " " + t.lane).toLowerCase().includes(text.toLowerCase())));
  const stuck = new Set(run.stuck.map((s) => s.task_id));
  // The chosen row, else the first that asks for attention: failed, stuck, running, then the first.
  const task = rows.find((t) => t.id === picked) || rows.find((t) => t.state === "failed")
    || rows.find((t) => stuck.has(t.id)) || rows.find((t) => t.state === "running") || rows[0];
  const columns = [
    // the no-break space keeps the mark on the line where the name starts, however long the name is
    { key: "id", label: "Task", className: "col-task", render: (t) => html`${critical.has(t.id)
      ? html`<span title="on the critical path">◆\u00a0</span>` : null}<span data-test="task-name">${t.id}</span>${t.lane ? html`<span class="sub" data-test="lane">${t.lane}</span>` : null}` },
    { key: "state", label: "State", render: (t) => html`<${TaskState} state=${t.state} />` },
    // a task's weight and class are known only with the plan, and a trace file has neither
    ...(run.origin === "run log" && run.critical_path
      ? [{ key: "size", label: "Class · weight", className: "col-size", render: (t) => sizeCell(run, t) }] : []),
    { key: "attempts", label: "Attempts", className: "num", render: (t) => attempts(run, t) ?? "—" },
    { key: "duration", label: "Actual · planned", className: "num", render: (t) =>
      `${ranWords(t, run)} · ${seconds(t.planned_seconds)}` },
    { key: "late", label: "Start vs plan", className: "col-late", render: delay },
  ];
  return html`<${Split} label="Selected task" detail=${task ? html`<${TaskDetail} run=${run} task=${task} />` : null}>
    <${Card} flush title="Tasks" note=${run.state === "running" ? html`<span data-test="path-left">${leftWords(run)}</span>` : null}>
      <div class="runs-bar">
        <${Select} label="State" data-test="state-filter" value=${state} onPick=${setState} all="all"
          options=${TASK_STATES.map((s) => [s, s])} />
        <${SearchField} label="Task" placeholder="id or lane" data-test="text-filter" value=${text} onInput=${setText} />
        <span class="note" data-test="shown">${rows.length} of ${plural(tasks.length, "task")}</span>
      </div>
      <${Table} data-test="tasks" caption="Tasks of the run" columns=${columns} rows=${rows} rowKey=${(t) => t.id}
        selected=${task && task.id} onPick=${setPicked} empty="No task matches these filters."
        foot=${run.origin === "run log"
          ? `Planned duration: the task's last earlier success, else its duration in this run, else one minute.${
            run.unlogged ? ` The log does not name ${plural(run.unlogged, "task")} still to start.` : ""}${
            tasks.some((t) => attempts(run, t) === null) ? ` A dash under Attempts: ${LOST}.` : ""}`
          : "Planned duration: the trace file's, else one minute."}
        rowProps=${(t) => ({ "data-task": t.id })} />
    <//>
  <//>`;
}

function RunDetail({ run, looking }) {
  return html`
    <${KpiRow} data-test="figures">${TASK_STATES.map((state) => {
      const count = countOf(run, state);
      const label = html`<svg class="kpi-mark" width="8" height="8" aria-hidden="true"><rect class=${FILL[state] || "fill-neutral"}
        width="8" height="8" rx="2" /></svg> ${WORDS[state]}`;
      return html`<${Kpi} key=${state} label=${label} value=${count} text=${count === 1 ? "task" : "tasks"}
        tone=${count ? INK[state] : undefined} data-test=${`count-${state}`} />`;
    })}<//>
    ${run.stuck.length ? html`<${DecisionStrip} data-test="stuck" kicker="Stuck"
      title=${`${plural(run.stuck.length, "running task")} past twice the planned duration`}
      text=${run.stuck.map((s) => `${s.task_id}: ${seconds(s.running_seconds)} so far, planned ${seconds(s.expected_seconds)}`).join("; ")} />` : null}
    <${TimelineCard} run=${run} looking=${looking} key=${`time-${run.run_id}`} />
    <${Tasks} run=${run} key=${run.run_id} />`;
}

// The lookup of a run's plan, which may take seconds: it starts when a person opens a run or asks to read again, never on
// the periodic refresh. `asked` marks a person's request, spent by the next answer about the run.
function usePlanLookup(base, run, chosen, tick, after) {
  const [looking, setLooking] = useState({ run: "", busy: false, error: null });
  const asked = useRef(false);
  const seen = useRef(tick);
  const latest = useRef(0);
  const reread = useRef(after);
  reread.current = after; // a lookup may end after another run was opened, and must read that one again, not its own
  useEffect(() => { asked.current = true; }, [chosen]);
  useEffect(() => {
    if (seen.current !== tick) asked.current = isAsked(tick);
    seen.current = tick;
  }, [tick]);
  const look = async (id) => {
    const mine = ++latest.current;
    const say = (busy, error) => { if (mine === latest.current) setLooking({ run: id, busy, error }); };
    say(true, null);
    try {
      await api(`${base}/plan?run_id=${encodeURIComponent(id)}`);
      await reread.current();
      say(false, null);
    } catch (error) {
      say(false, error);
    }
  };
  useEffect(() => {
    if (!run.data || !asked.current) return;
    asked.current = false;
    if (run.data.plan.state === "unlooked") look(run.data.run_id);
  }, [run.data]);
  return [looking, () => { asked.current = true; }];
}

export default function RunsScreen({ panel, view, tick }) {
  const base = `/api/panels/${encodeURIComponent(panel.id)}`;
  const history = useResource(`${base}/runs`, tick);
  const [chosen, setChosen] = useState(view || "");
  useEffect(() => { setChosen(view || ""); }, [view]);
  const recorded = Boolean(history.data && history.data.runs.length);
  const run = useResource(recorded ? `${base}/run${chosen ? `?run_id=${encodeURIComponent(chosen)}` : ""}` : null, tick);
  const data = recorded ? run.data : null;
  const [looking, ask] = usePlanLookup(base, run, chosen, tick, () => Promise.all([run.reload(), history.reload()]));
  // A person's "Read again" on one read of this screen asks for the plan too.
  const [listRead, runRead] = [history, run].map((read) => ({ ...read, again: () => { ask(); return read.again(); } }));
  const open = (id) => { location.hash = "#/" + panel.id + (id ? "/" + id : ""); };
  return html`<div class="runs stack" data-test="runs">
    <${PageHead} panel=${panel} view=${view} badges=${data ? html`<code data-test="run-id">${data.run_id}</code>` : null}
      lead=${data ? html`<${Summary} run=${data} />` : ""}
      actions=${recorded ? html`<${Select} label="Run" data-test="run-picker" value=${chosen} onPick=${open} all="latest"
        options=${history.data.runs.map((r) => [r.run_id, `${r.run_id} · ${r.state} · ${plural(r.progress.total, "task")}${named(
          NOT_RUN_YET.map((s) => [s, r.progress[s]]))} · ${r.origin}`])} />` : null} />
    <${Behind} resources=${[listRead, runRead]} />
    <${ResourceView} resource=${listRead} isEmpty=${(d) => !d.runs.length && !d.problems.length && !d.skipped}
      empty="No run recorded yet: pass a RunLogSink as the runner's events, or write a trace file.">${(found) => html`
      ${found.problems.length ? html`<${Card} title="Trace files that did not load">
        <ul data-test="problems">${found.problems.map((p) => html`<li>${p.file}: ${p.error}</li>`)}</ul><//>` : null}
      ${found.skipped ? html`<p class="notice" role="status" data-test="skipped">${plural(found.skipped, "line")} of the run log could not be read, so a run may be missing or incomplete.</p>` : null}
      ${found.runs.length ? html`<${ResourceView} resource=${runRead}>${(one) => html`<${RunDetail} run=${one} looking=${looking} />`}<//>` : null}`}<//>
  </div>`;
}
