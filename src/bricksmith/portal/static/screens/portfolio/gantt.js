// The Gantt view of the portfolio screen, drawn from the "gantt" read and nothing else: a fixed column of names beside
// an SVG calendar, rows grouped by epic. A bar spans a spec's own start..end (only a target: a diamond); the bar of an
// epic without dates of its own spans the specs under it. The state is a colour and a word; the critical path is
// outlined and marked "◆ critical", so colour never carries anything alone.
import {
  html, useState, useRef, useLayoutEffect, useResource, ResourceView, PageHead, Card, KpiRow, Kpi, FilterBar, Segmented,
  Select, Table, Empty, Behind, atLeast, plural, route,
} from "/static/js/kit.js";

const DAY = 86_400_000;
const PER_DAY = { week: 7, month: 3 };
const SIZE = { head: 54, epic: 44, spec: 38, tall: 52, pad: 8 }; // portfolio.css draws the name column with the same heights
const UNDATED = 60; // the specs without a date listed at once; the rest unfold
const ONE_LINE = 24; // the longest status that fits one line of the narrowest name column
const STATES = { done: "Done", building: "In progress", open: "Not started", blocked: "Blocked", unmerged: "Not merged", dropped: "Dropped", unread: "Not read" };
const ASIDE = ["unmerged", "dropped", "unread"];  // in the legend only when a bar is one
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const parse = (iso) => Date.parse(iso + "T00:00:00Z");
const day = (ms) => new Date(ms).toISOString().slice(0, 10);
const byStart = (a, b) => a.start.localeCompare(b.start) || a.id.localeCompare(b.id, undefined, { numeric: true });
const epicHref = (id) => route("tasks", "epic:" + id);
const width = (text) => text.length * 6.4 + 12; // of an 11px bold label, rounded up

// The groups with their own bar and their spec bars; what no epic lists comes last.
function groupsOf(data) {
  const byId = new Map(data.bars.map((b) => [b.id, b]));
  const groups = data.groups.map((g) => {
    const specs = g.bars.filter((id) => id !== g.id).map((id) => byId.get(id)).sort(byStart);
    const own = g.own ? byId.get(g.id) : null;
    const under = specs.length ? { start: specs[0].start, end: specs.map((b) => b.end).sort().at(-1) } : null;
    // An epic with only a target has no extent of its own: its bar spans its specs and the target stays a diamond.
    const span = own && !own.milestone ? own : under || own;
    return { ...g, specs, own, span };
  });
  const listed = new Set(groups.flatMap((g) => [...g.specs.map((b) => b.id), ...(g.own ? [g.id] : [])]));
  const rest = data.bars.filter((b) => !listed.has(b.id)).sort(byStart);
  return rest.length ? [...groups, { id: "", title: "No epic", specs: rest }] : groups;
}

// Every row of the chart with its top: the epic, then its specs while it is open.
function rowsOf(groups, closed) {
  let y = SIZE.head;
  const rows = [];
  const add = (row, h) => { rows.push({ ...row, y, h }); y += h; };
  groups.forEach((group) => {
    add({ kind: "epic", key: "epic:" + group.id, group }, noteOf(group).length > ONE_LINE + 4 ? SIZE.tall : SIZE.epic); // a smaller indent
    if (closed.includes(group.id)) return;
    group.specs.forEach((bar) => add({ kind: "spec", key: `${group.id}:${bar.id}`, group, bar },
      statusOf(bar).length > ONE_LINE ? SIZE.tall : SIZE.spec));
  });
  return { rows, height: y + SIZE.pad };
}

// A status is never cut: a long one takes a second line and its row grows.
const statusOf = (b) => [STATES[b.state], b.critical ? "critical path" : "", b.slip_days ? `${b.slip_days} days late` : ""]
  .filter(Boolean).join(" · ");
const barWords = (b) => `${STATES[b.state]}${b.critical ? " ◆ critical" : ""}${b.slip_days ? ` +${b.slip_days}d` : ""}`;

// What stands under an epic's name: its counts, and the word the Portfolio and the epic's own screen give it.
const noteOf = (group) => {
  const c = group.counts;
  if (!c) return plural(group.specs.length, "spec");
  const done = atLeast(c.done, c.unread);
  return `${plural(c.total, "spec")} · ${done === null ? "done: not known" : `${done} done`} · ${group.health.label}`;
};

function Names({ rows, height, closed, toggle }) {
  return html`<div class="gantt-names"><div class="gantt-names-head">Epic and specs</div>
    ${rows.map(({ kind, key, group, bar, h }) => (kind === "epic"
      ? html`<div class=${"gantt-name gantt-name-epic" + (h === SIZE.tall ? " gantt-name-tall" : "")} key=${key} data-group=${group.id}>
          <button type="button" class="pf-caret" aria-expanded=${!closed.includes(group.id)}
            aria-label=${`${closed.includes(group.id) ? "Expand" : "Collapse"} ${group.id ? "epic " + group.id : "specs without an epic"}`}
            onClick=${() => toggle(group.id)}>${closed.includes(group.id) ? "▸" : "▾"}</button>
          <span class="pf-name">${group.id ? html`<a href=${epicHref(group.id)} title=${group.title}>#${group.id} ${group.title}</a>`
            : html`<strong>${group.title}</strong>`}
            <span class="note" title=${group.health && group.health.reason}>${noteOf(group)}</span></span></div>`
      : html`<div class=${"gantt-name" + (h === SIZE.tall ? " gantt-name-tall" : "")} key=${key}><i class=${"swatch swatch-" + bar.state} aria-hidden="true"></i>
          <span class="pf-name"><a href=${route("tasks", "spec:" + bar.id)} title=${bar.title}>#${bar.id} ${bar.title}</a>
            <span class="note">${statusOf(bar)}</span></span></div>`))}
  </div>`;
}

function Shape({ bar, x, top, h, chart }) {
  const x1 = x(parse(bar.start)), x2 = x(parse(bar.end) + DAY), mid = top + h / 2;
  const w = bar.milestone ? 18 : Math.max(6, x2 - x1);
  const words = barWords(bar);
  // no ink of the tokens reads at 4.5:1 on the dark theme's critical fill, so a blocked bar has its word beside it
  const inside = !bar.milestone && bar.state !== "blocked" && !ASIDE.includes(bar.state) && w >= width(words);
  const after = !inside && x1 + w + width(words) <= chart;
  return html`<g class=${`bar state-${bar.state}${bar.critical ? " critical" : ""}`} data-bar=${bar.id}
      data-critical=${bar.critical ? "yes" : "no"} data-milestone=${bar.milestone ? "yes" : "no"} data-state=${bar.state}>
    <title>${`#${bar.id} ${bar.title}: ${bar.start} to ${bar.end}, ${words}`}</title>
    ${bar.milestone ? html`<path d=${`M${x1},${mid} l9,-9 l9,9 l-9,9 z`} class="bar-shape" />`
      : html`<rect x=${x1} y=${mid - 11} width=${w} height="22" rx="4" class="bar-shape" />`}
    <text class=${inside ? "bar-inside" : "bar-beside"} x=${inside ? x1 + 7 : after ? x1 + w + 6 : x1 - 6}
      text-anchor=${inside || after ? "start" : "end"} y=${mid + 4}>${words}</text></g>`;
}

// The epic's bar: a track over its span, filled by the share of its specs that are done, with that share in words.
function EpicBar({ row, x, chart }) {
  const { group, y, h } = row;
  const mid = y + h / 2;
  const span = group.span;
  const c = group.counts;
  const share = c && c.total ? c.done / c.total : 0;
  // with a spec not read the share is a floor, and a floor of none is not said
  // a floor is rounded down: it never says more than was read, nor 100% with a spec not read
  const percent = c && c.total ? atLeast((c.unread ? Math.floor : Math.round)((c.done * 100) / c.total), c.unread) : null;
  const words = percent === null ? "" : `${percent}% done`;
  const x1 = span ? x(parse(span.start)) : 0;
  const w = span ? Math.max(6, x(parse(span.end) + DAY) - x1) : 0;
  const after = x1 + w + width(words) + 14 <= chart;
  const own = group.own;
  return html`<g class=${"epic-bar" + (own && own.critical ? " critical" : "")} data-group-bar=${group.id}
      data-bar=${own ? own.id : undefined} data-critical=${own ? (own.critical ? "yes" : "no") : undefined}>
    ${span ? html`<title>${`${group.title}: ${span.start} to ${span.end}${words ? ", " + words : ""}`}</title>
      <rect class="epic-track" x=${x1} y=${mid - 7} width=${w} height="14" rx="3" />
      <rect class="epic-done" x=${x1} y=${mid - 7} width=${w * share} height="14" rx="3" />
      <text class="bar-beside" x=${after ? x1 + w + 12 : x1 - 6} text-anchor=${after ? "start" : "end"} y=${mid + 4}>${words}</text>` : null}
    ${group.target ? html`<path class="target" data-target=${group.id} d=${`M${x(parse(group.target))},${mid - 7} l7,7 l-7,7 l-7,-7 z`}>
      <title>${`Target ${group.target}`}</title></path>` : null}</g>`;
}

function Chart({ data, rows, height }) {
  const { bars, edges, today, zoom } = data;
  const perDay = PER_DAY[zoom] || PER_DAY.week;
  const times = [today, ...bars.flatMap((b) => [b.start, b.end]), ...data.groups.map((g) => g.target).filter(Boolean)].map(parse);
  const from = Math.min(...times) - 10 * DAY;
  const to = Math.max(...times) + 30 * DAY;
  const x = (ms) => ((ms - from) / DAY) * perDay;
  const chart = x(to);
  const months = [], weeks = [];
  for (let t = from; t <= to; t += DAY) {
    const d = new Date(t);
    if (d.getUTCDate() === 1) months.push(t);
    if (zoom === "week" && d.getUTCDay() === 1) weeks.push(t);
  }
  const at = new Map(); // the first row of each spec bar
  rows.forEach((r) => {
    const bar = r.bar || (r.group && r.group.own);
    if (bar && !at.has(bar.id)) at.set(bar.id, { bar, y: r.y + r.h / 2, h: r.h });
  });
  const box = useRef(null);
  const now = x(parse(today));
  useLayoutEffect(() => { if (box.current) box.current.scrollLeft = Math.max(0, now - box.current.clientWidth / 2); }, [zoom, from]);
  return html`<div class="graph-scroll" ref=${box} tabindex="0" role="region" aria-label="Calendar, scrolls sideways">
    <svg class="gantt" data-test="gantt" data-zoom=${zoom} viewBox=${`0 0 ${chart} ${height}`} width=${chart} height=${height}
        role="img" aria-label="Gantt chart of the dated specs">
      <defs><marker id="gantt-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto">
        <path d="M0,0 L10,5 L0,10 z" class="edge-head" /></marker></defs>
      <rect class="head-band" x="0" y="0" width=${chart} height=${SIZE.head} />
      ${rows.filter((r) => r.kind === "epic").map((r) => html`<rect class="epic-band" x="0" y=${r.y} width=${chart} height=${r.h} />`)}
      ${rows.map((r) => html`<line class="rule" x1="0" x2=${chart} y1=${r.y + r.h} y2=${r.y + r.h} />`)}
      ${months.map((t) => html`<g class="tick tick-month" data-tick=${day(t)}>
        <line x1=${x(t)} x2=${x(t)} y1="0" y2=${height} />
        <text x=${x(t) + 4} y="15">${MONTHS[new Date(t).getUTCMonth()]} ${day(t).slice(2, 4)}</text></g>`)}
      ${weeks.map((t) => html`<g class="tick" data-tick=${day(t)}>
        <line x1=${x(t)} x2=${x(t)} y1="22" y2=${height} />
        <text x=${x(t) + 4} y="32">${day(t).slice(8)}</text></g>`)}
      <g class="today" data-test="today-line" data-today=${today}>
        <line x1=${now} x2=${now} y1="38" y2=${height} />
        <text x=${now + 4} y="49">today ${today}</text></g>
      ${rows.map((r) => (r.kind === "epic" ? html`<${EpicBar} row=${r} x=${x} chart=${chart} />`
        : html`<${Shape} bar=${r.bar} x=${x} top=${r.y} h=${r.h} chart=${chart} />`))}
      ${edges.filter((e) => at.has(e.from) && at.has(e.to)).map((e) => {
        const a = at.get(e.from), b = at.get(e.to);
        const x1 = x(parse(a.bar.end) + DAY), x2 = x(parse(b.bar.start));
        const mid = (x1 + x2) / 2;
        // The arrow always arrives from the left, or its head would cover the word inside the bar it points at.
        const between = a.y + (b.y > a.y ? 1 : -1) * (a.h / 2);
        const d = x2 - x1 >= 16 ? `M${x1},${a.y} C${mid},${a.y} ${mid},${b.y} ${x2 - 1},${b.y}`
          : `M${x1},${a.y} h5 V${between} H${x2 - 11} V${b.y} H${x2 - 1}`;
        return html`<path class="edge" data-edge=${`${e.from}->${e.to}`} marker-end="url(#gantt-arrow)" d=${d} />`;
      })}
    </svg></div>`;
}

function Legend({ targets, bars }) {
  return html`<p class="pf-legend">
    <span><i class="swatch swatch-epic-done" aria-hidden="true"></i>Epic bar: share of its specs done</span>
    <span><i class="swatch swatch-epic-rest" aria-hidden="true"></i>Epic bar: the rest</span>
    ${Object.entries(STATES).filter(([kind]) => !ASIDE.includes(kind) || bars.some((b) => b.state === kind)).map(([kind, word]) => html`<span><i class=${"swatch swatch-" + kind} aria-hidden="true"></i>${word}</span>`)}
    <span>◆ critical: on the critical path</span>${targets ? html`<span><i class="swatch swatch-target" aria-hidden="true"></i>Epic target</span>` : null}</p>`;
}

const names = (list, why) => (list.length
  ? list.slice(0, 3).map((b) => `#${b.id} ${b.title}`).join(" · ") + (list.length > 3 ? ` · and ${list.length - 3} more` : "")
  : why || "none");

function Figures({ data }) {
  const late = data.bars.filter((b) => b.slip_days && !["done", "dropped"].includes(b.state));
  const blocked = data.bars.filter((b) => b.state === "blocked");
  // the slip of a spec not read is not known, so the count of those that slip is a floor
  const unseen = data.groups.some((g) => g.counts.unread) || data.bars.some((b) => b.state === "unread") ? "a spec was not read" : "";
  // what a spec of an unread epic or a spec not read waits on is not known, nor which spec of unread tasks is blocked
  const counts = data.groups.map((g) => g.counts);
  const why = [data.unreadable.length ? "an epic could not be read" : "", counts.some((c) => c.unread) ? "a spec was not read" : "",
    data.tasks_unread || counts.some((c) => c.unchecked) ? "tasks were not all read" : ""].filter(Boolean).join(" and ");
  return html`<${KpiRow} data-test="gantt-figures">
    <${Kpi} label="Slipping specs on the calendar" value=${atLeast(late.length, unseen) ?? "—"} tone=${late.length ? "critical" : undefined} text=${names(late, unseen && `not known while ${unseen}`)} />
    <${Kpi} label="Blocked specs on the calendar" value=${atLeast(blocked.length, why) ?? "—"} tone=${blocked.length ? "critical" : undefined} text=${names(blocked, why && `not known while ${why}`)} />
    <${Kpi} label="Open specs without dates" value=${data.undated.length} text="listed below, not on the calendar" /><//>`;
}

function Bars({ bars }) {
  return html`<${Card} flush title="The same bars as a table"><${Table} rows=${bars} rowKey=${(b) => b.id} data-test="gantt-table"
    rowProps=${(b) => ({ "data-bar-row": b.id })} caption="Dated specs" columns=${[
      { key: "title", label: "Spec", render: (b) => `#${b.id} ${b.title}` },
      { key: "start", label: "Start", className: "num" }, { key: "end", label: "End", className: "num" },
      { key: "milestone", label: "Kind", render: (b) => (b.milestone ? "◇ target only" : "bar") },
      { key: "critical", label: "Path", render: (b) => (b.critical ? "◆ critical" : "off the path") },
      { key: "slip_days", label: "Slip", render: (b) => (b.slip_days ? `${b.slip_days} days` : "none") }]} /><//>`;
}

function Calendar({ data }) {
  const [closed, setClosed] = useState([]);
  const groups = groupsOf(data);
  const { rows, height } = rowsOf(groups, closed);
  const toggle = (id) => setClosed(closed.includes(id) ? closed.filter((c) => c !== id) : [...closed, id]);
  return html`<${Card} flush data-test="calendar" title="Calendar" actions=${html`<span class="page-actions">
      <button type="button" class="btn btn-small" onClick=${() => setClosed([])}>Expand all</button>
      <button type="button" class="btn btn-small" onClick=${() => setClosed(groups.map((g) => g.id))}>Collapse all</button></span>`}>
    <div class="gantt-frame"><${Names} rows=${rows} height=${height} closed=${closed} toggle=${toggle} />
      <${Chart} data=${data} rows=${rows} height=${height} /></div>
    <${Legend} bars=${data.bars} targets=${data.groups.some((g) => g.target)} /><//>`;
}

// The specs the calendar leaves out. Without dates to read, no spec is said to have one or to have none.
function Undated({ data: d }) {
  if (d.dates_unread) return html`<${Card} title="Without dates" data-test="undated"><p class="note">Not known: ${d.dates_unread}.</p><//>`;
  const open = d.bars.some((b) => b.phase === "plans");
  const listed = (specs) => html`<ul class="pf-undated">${specs.map((u) => html`<li data-undated=${u.id}>#${u.id} ${u.title}</li>`)}</ul>`;
  return html`<${Card} title=${`Without dates (${d.undated.length})`} data-test="undated">
    ${d.undated.length ? html`${listed(d.undated.slice(0, UNDATED))}
        ${d.undated.length > UNDATED ? html`<details><summary>and ${d.undated.length - UNDATED} more</summary>${listed(d.undated.slice(UNDATED))}</details>` : null}`
      : html`<p class="note">${open ? "Every open spec in this view has a date." : "No open spec in this view."}</p>`}<//>`;
}

export function GanttView({ panel, view, tick, query, Source }) {
  const [filters, setFilters] = useState({ epic: "", zoom: "week" });
  const res = useResource(query("gantt", filters), tick);
  return html`<div class="stack" data-test="gantt-view">
    <${PageHead} panel=${panel} view=${view} lead="Dated specs on a calendar, grouped by epic. A spec without a date is listed apart."
      actions=${html`<a class="btn" href=${route("portfolio")}>Open the Portfolio</a>`} />
    <${Behind} resources=${[res]} />
    <${ResourceView} resource=${res}>${(d) => html`<div class="stack">
      <${FilterBar}>
        <${Segmented} label="Zoom" options=${[["week", "Weeks"], ["month", "Months"]]} value=${filters.zoom}
          onPick=${(zoom) => setFilters({ ...filters, zoom })} data-test="gantt-zoom" />
        <${Select} label="Epic" value=${filters.epic} onPick=${(epic) => setFilters({ ...filters, epic })}
          options=${d.epics.map((e) => [e.id, `#${e.id} ${e.title}`])} all="All" data-test="gantt-epic" /><//>
      ${d.tasks_unread ? html`<p class="notice" role="status" data-test="tasks-unread">Which specs are blocked was not all read. ${d.tasks_unread}</p>` : null}
      ${d.unreadable.length ? html`<p class="notice notice-error" role="alert">Could not read ${d.unreadable.map((i) => "#" + i).join(", ")}: its specs are not grouped.</p>` : null}
      ${d.bars.length ? html`<${Calendar} data=${d} />
        <p class="note" data-test="critical-path">${d.critical_path.length ? `◆ Critical path: ${d.critical_path.map((i) => "#" + i).join(" → ")}` : "No critical path."}</p>
        <${Figures} data=${d} />
        <${Bars} bars=${d.bars} />`
        : html`<${Card}><div data-test="gantt-empty"><${Empty} text=${d.reason} /></div><//>`}
      <${Undated} data=${d} />
      <${Source} cli=${d.cli} /></div>`}<//></div>`;
}
