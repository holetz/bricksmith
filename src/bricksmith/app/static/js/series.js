// The Series tab: filters and the rich series chart (Apache ECharts, vendored). One selection draws the full view with
// limits, trend band and marks; several segments, metrics or versions draw one line each.
import { html, useState, useMemo } from "./lib.js";
import { Badge, Block, CutNote, Figure, MarksCut, NOT_READ, Reading, ScaleNote, ok } from "./ui.js";
import { ChartFrame, matchesAlert } from "./charts/core.js";
import { MultiSelect } from "./charts/filters.js";
import { columnsFor, seriesOption, seriesRows, SERIES_COLUMNS } from "./charts/series-chart.js";
import { periodsModel, periodsOption, periodsOf, periodsRows, PERIODS_COLUMNS } from "./charts/periods.js";
import { heatmapModel, heatmapOption, heatmapRows, HEATMAP_COLUMNS, OVERALL } from "./charts/heatmap.js";
import { atLeast, exact, figure, finite, label, periodOf, plural, show, tone, words } from "./format.js";
import { at, besides, latestPeriod, lightOf, rank, sameSeries, saysOf, scaled, streak, worst, worstBy } from "./readings.js";
import { facets, stateOf } from "./queue.js";

const distinct = (points, field) => [...new Set(points.map((p) => p[field] ?? "").filter((v) => v !== ""))].sort(
  (a, b) => String(a).localeCompare(String(b), undefined, { numeric: true }));
const VIEWS = [["series", "Series"], ["heatmap", "Heat map"], ["periods", "Compare periods"]];

// The selection of one filter: what the analyst chose that still exists, else the default.
const keep = (picked, options, fallback) => {
  const live = (picked || []).filter((v) => options.some((o) => o.value === v));
  return live.length ? live : fallback;
};
// The options that have a point among ``points``, else all of them: a default must draw something when anything can.
const withPoints = (options, points, field) => {
  const live = options.filter((o) => points.some((p) => (p[field] ?? "") === o.value));
  return (live.length ? live : options).map((o) => o.value);
};
const only = (points, field, values) => points.filter((p) => values.includes(p[field] ?? ""));

// The latest period in short: its alerts, where the drawn metric is worst, and the way into the queue.
function Incident({ points, period, alerts, metric, column, onOpenAlerts, compare }) {
  const mine = (alerts.data || []).filter((a) => matchesAlert(a, { period }));
  const segments = worstBy(at(points, period).filter((p) => p.metric === metric && (p.column || "") === column), "segment")
    .sort((a, b) => Math.abs(Number(b.point.value) || 0) - Math.abs(Number(a.point.value) || 0)).slice(0, 4);
  const top = Math.max(...segments.map((s) => Math.abs(Number(s.point.value) || 0)), 1e-9);
  const red = mine.some((a) => tone(a.severity) === "red");
  return html`<${Block} title=${"Period " + period} testid="incident" resource=${alerts}
      actions=${ok(alerts) ? html`<span class=${"tag " + (mine.length ? (red ? "red" : "yellow") : "green")}>${plural(mine.length, "alert")}</span>`
        : alerts.error ? html`<span class="tag">${NOT_READ}</span>` : null}>
    <div class="stack">${mine.length ? html`<div class="tight">${mine.slice(0, 3).map((a) => html`<div class="alert-line"><${Badge} value=${a.severity || "open"} square=${true} />
        <span>${a.message}</span></div>`)}</div>` : ok(alerts) ? html`<p class="subtle">No open alert in the latest period.</p>` : null}
      ${segments.length > 1 ? html`<div class="tight"><h4>${label(metric)} by segment</h4>${segments.map(({ key, point }) => html`<div class="share"><span>${key || "Whole table"}</span>
        <svg class="figure" height="6" width="90" viewBox="0 0 90 6" aria-hidden="true"><rect class="none" width="90" height="6" rx="3" />
          ${finite(point.value) ? html`<rect class=${tone(lightOf(point)) || "none"} width=${(90 * Math.abs(Number(point.value))) / top} height="6" rx="3" />` : null}</svg>
        <strong><${Figure} point=${point} /></strong></div>`)}</div>` : null}
      <div class="tags">${mine.length ? html`<button type="button" class="btn strong" onClick=${() => onOpenAlerts({ alert_id: "", column: "", metric: "", segment: "", period, text: period })}>Triage the period</button>` : null}
        <button type="button" class="btn" onClick=${compare}>Compare periods</button></div></div></${Block}>`;
}

function MarksCard({ marks, openMarks }) {
  const held = marks.data || [];
  return html`<${Block} title="Marks in force" resource=${marks}><${MarksCut} cut=${marks.cut} />${held.length ? html`<ul class="entries">${held.slice(0, 4).map((m) => html`<li>
      <strong>${[m.period, m.mark && words(m.mark), m.column, m.metric].filter(Boolean).join(" · ")}</strong>
      <span class="reason">${[m.reason, m.author, m.valid_until && "until " + show("valid_until", m.valid_until)].filter(Boolean).join(" · ")}</span></li>`)}</ul>
      ${held.length > 4 ? html`<button type="button" class="btn link" onClick=${openMarks}>See ${marks.cut ? "the" : "all"} ${held.length}${marks.cut ? " that were read" : ""}</button>` : null}`
    : ok(marks) ? html`<p class="subtle">${marks.cut ? "No mark that was read is in force." : "No mark in force."}</p>` : null}</${Block}>`;
}

// Every column (every version, for a model) in the latest period: one coloured value per metric, the trend and the alert.
function Columns({ kind, points, period, alerts, pick }) {
  const field = kind === "model" ? "model_version" : "column";
  const latest = at(points, period);
  const metrics = distinct(latest, "metric").slice(0, 6);
  const cell = (key, metric) => worst(latest.filter((p) => (p[field] || "") === key && p.metric === metric && !p.segment))
    || worst(latest.filter((p) => (p[field] || "") === key && p.metric === metric));
  const trend = (mine) => {
    const judged = mine.map((p) => (p && p.raw) || p) // the band is of the measured value
      .filter((p) => p && finite(p.value) && finite(p.trend_lower) && finite(p.trend_upper));
    if (!judged.length) return "—";
    const out = judged.filter((p) => Number(p.value) < Number(p.trend_lower) || Number(p.value) > Number(p.trend_upper));
    return out.length ? "out of the band: " + out.map((p) => p.metric).join(", ") : "in the band";
  };
  const alertOf = (key) => {
    if (!ok(alerts)) return alerts.error ? NOT_READ : "…";
    const mine = (alerts.data || []).filter((a) => matchesAlert(a, { period }) && (kind === "model"
      ? String(a.model_version ?? String(a.alert_id).split("|")[1]) === key : facets(a, kind).column === key));
    if (!mine.length) return "—";
    const lead = [...mine].sort((a, b) => rank(b.severity) - rank(a.severity))[0];
    return `${(stateOf(lead) || "open").replace(/_/g, " ")} · ${words(lead.severity).toLowerCase()}${mine.length > 1 ? ` (${mine.length})` : ""}`;
  };
  return html`<section class="card card-flush" data-test="columns"><header><h2>${kind === "model" ? "Versions" : "Columns"} in period ${period}</h2>
      <span class="note end">the whole table, else its worst segment</span></header>
    <div class="table-wrap"><table data-test="columns-table"><thead><tr><th>${kind === "model" ? "Version" : "Column"}</th>${metrics.map((m) => html`<th>${m}</th>`)}
      <th>Trend</th><th>Alert</th></tr></thead><tbody>${worstBy(latest, field).map(({ key }) => {
        const mine = metrics.map((m) => cell(key, m));
        return html`<tr key=${key}><td><button type="button" class="name" onClick=${() => pick(key, worst(mine.filter(Boolean)))}>${kind === "model" ? "v" + key : key || "(table)"}</button></td>
          ${mine.map((p) => html`<td>${p ? html`<${Reading} point=${p} />${p.scale ? html`<span class="sub" title=${p.scale}>${p.unjudged ? "as measured"
            : html`measured ${figure(p.measured_value)}`}</span>` : null}` : "—"}</td>`)}
          <td class="muted">${trend(mine)}</td><td>${alertOf(key)}</td></tr>`;
      })}</tbody></table></div></section>`;
}

export function SeriesTab({ kind, resource, alerts, marks, theme, onOpenAlerts, openMarks }) {
  const [asTable, setAsTable] = useState(false);
  const [filter, setFilter] = useState({});
  const [view, setView] = useState("series");
  const [rowsBy, setRowsBy] = useState("column");
  const [pair, setPair] = useState({ first: "", second: "" });
  const points = useMemo(() => scaled(resource.data || []), [resource.data]);
  const options = useMemo(() => {
    const segments = distinct(points, "segment").map((v) => ({ value: v, text: v }));
    if (points.some((p) => !p.segment)) segments.unshift({ value: "", text: OVERALL });
    const plain = (field) => distinct(points, field).map((v) => ({ value: v, text: v }));
    return {
      column: plain("column"), metric: plain("metric"), segment: segments,
      version: plain("model_version").map((o) => ({ ...o, text: "v" + o.value })),
    };
  }, [points]);
  // Each default is taken from the points left by the choices before it, so the first screen has a series to draw.
  const column = options.column.some((o) => o.value === filter.column) ? filter.column : options.column[0]?.value || "";
  const inColumn = points.filter((p) => !column || p.column === column);
  const metrics = keep(filter.metric, options.metric, withPoints(options.metric, inColumn, "metric").slice(0, 1));
  const inMetric = only(inColumn, "metric", metrics);
  const segments = keep(filter.segment, options.segment, withPoints(options.segment, inMetric, "segment").slice(0, 1));
  const inSegment = only(inMetric, "segment", segments);
  const chosen = {
    column, metric: metrics, segment: segments,
    version: keep(filter.version, options.version, withPoints(options.version, inSegment, "model_version").slice(-1)),
  };
  const set = (name) => (value) => setFilter({ ...filter, [name]: value });

  const entries = useMemo(() => {
    const out = [];
    const versions = options.version.length ? chosen.version : [""];
    for (const metric of chosen.metric) for (const segment of chosen.segment) for (const version of versions) {
      const mine = points.filter((p) => (!chosen.column || p.column === chosen.column) && p.metric === metric
        && (p.segment || "") === segment && (!version || p.model_version === version));
      if (!mine.length) continue;
      const parts = [];
      if (chosen.metric.length > 1) parts.push(label(metric));
      if (chosen.segment.length > 1) parts.push(segment || OVERALL);
      if (versions.length > 1) parts.push("v" + version);
      out.push({ name: parts.join(" · ") || label(metric), points: mine });
    }
    return out;
  }, [points, chosen.column, chosen.metric.join("|"), chosen.segment.join("|"), chosen.version.join("|")]);
  const metric = chosen.metric.length === 1 ? chosen.metric[0] : "";
  const build = useMemo(() => (t) => seriesOption(entries, metric, t), [entries, metric]);

  const model = useMemo(() => heatmapModel(
    points.filter((p) => p.metric === chosen.metric[0] && (rowsBy === "column" || !chosen.column || p.column === chosen.column)),
    rowsBy), [points, chosen.metric[0], chosen.column, rowsBy]);
  const heatRows = useMemo(() => heatmapRows(model), [model]);
  const tableRows = useMemo(() => seriesRows(entries), [entries]);
  const buildHeat = useMemo(() => (t) => heatmapOption(model, t), [model]);
  const scoped = useMemo(() => points.filter((p) => (!chosen.column || p.column === chosen.column) && p.metric === chosen.metric[0]),
    [points, chosen.column, chosen.metric[0]]);
  const allPeriods = useMemo(() => periodsOf(scoped), [scoped]);
  const picked = {
    first: allPeriods.includes(pair.first) ? pair.first : allPeriods[allPeriods.length - 2] || allPeriods[0] || "",
    second: allPeriods.includes(pair.second) ? pair.second : allPeriods[allPeriods.length - 1] || "",
  };
  const compare = useMemo(() => periodsModel(scoped, picked.first, picked.second), [scoped, picked.first, picked.second]);
  const buildPeriods = useMemo(() => (t) => periodsOption(compare, t), [compare]);
  const periodRows = useMemo(() => periodsRows(compare), [compare]);
  // A click on a point of the series chart selects the alerts of that series and period in the Alerts tab.
  const openAlerts = ({ data }) => {
    const point = data && data.point;
    if (!point || !onOpenAlerts) return;
    const period = periodOf(point);
    const segment = point.segment || "";
    onOpenAlerts({
      alert_id: point.alert_id || "", column: point.column || "", metric: point.metric || "", segment, period,
      text: [point.column, point.metric, segment, period].filter(Boolean).join(" · "),
    });
  };
  // A cell opens the series of its row: the same filters, narrowed to that column or segment.
  const openCell = ({ data }) => {
    const point = data && (data.cell ? data.cell.point : data.point);
    if (!point) return;
    setFilter({ ...filter, column: point.column || chosen.column, metric: [point.metric], segment: [point.segment || ""] });
    setView("series");
    setAsTable(false);
  };

  const period = latestPeriod(points);
  const own = entries.length === 1 ? sameSeries(points, entries[0].points[0]) : [];
  const last = own[own.length - 1] || null;
  const run = streak(own, resource.cut);
  const columns = html`<label class="field"><span>${label("column")}</span>
    <select value=${chosen.column} onChange=${(e) => set("column")(e.target.value)} data-test="filter-column">
      ${options.column.map((o) => html`<option value=${o.value}>${o.text}</option>`)}
    </select></label>`;
  const multi = (name, title) => html`<${MultiSelect} name=${name} title=${title} options=${options[name]}
    selected=${chosen[name]} onChange=${set(name)} />`;
  const none = html`<div class="empty">No point matches these filters.</div>`;
  const frame = { theme, tall: true, asTable };
  return html`<div class="split"><div class="split-main"><${Block} resource=${resource} testid="series" kind="chart-card">
    <div class="filters">${options.column.length ? columns : null}${multi("metric", "Metric")}${multi("segment", "Segment")}
      ${options.version.length > 1 ? multi("version", "Version") : null}
      <div class="segmented end" role="group" aria-label="Chart view">${VIEWS.map(([id, text]) => html`<button type="button"
        aria-pressed=${view === id && !asTable} data-test=${"view-" + id} onClick=${() => { setView(id); setAsTable(false); }}>${text}</button>`)}
        <button type="button" aria-pressed=${asTable} data-test="chart-table-toggle" onClick=${() => setAsTable(!asTable)}>Table</button></div></div>
    <${CutNote} cut=${resource.cut} /><${ScaleNote} points=${view === "series" ? entries.flatMap((e) => e.points) : scoped} />
    ${view === "heatmap" ? html`<div class="filters"><label class="field"><span>Rows by</span>
      <select value=${rowsBy} onChange=${(e) => setRowsBy(e.target.value)} data-test="heatmap-rows">
        <option value="column">Column</option><option value="segment">Segment</option></select></label>
        <span class="subtle">A cell takes the worst light of its points; press one to open its series.</span></div>
      ${model.cells.length ? html`<${ChartFrame} key="heatmap" ...${frame} build=${buildHeat} onPick=${openCell} testid="heatmap"
        columns=${columnsFor(HEATMAP_COLUMNS, heatRows)} rows=${heatRows} filename="heatmap"
        summary=${`Heatmap of the ${label(chosen.metric[0] || "metric")} light: ${model.rows.length} rows by ${model.periods.length} periods`} />` : none}`
    : view === "periods" ? html`<div class="filters">${["first", "second"].map((which) => html`<label class="field">
      <span>${which === "first" ? "Compare" : "With"}</span><select value=${picked[which]} data-test=${"periods-" + which}
        onChange=${(e) => setPair({ ...picked, [which]: e.target.value })}>
        ${allPeriods.map((v) => html`<option value=${v}>${v}</option>`)}</select></label>`)}</div>
      ${compare.rows.length ? html`<${ChartFrame} key="periods" ...${frame} build=${buildPeriods} onPick=${openCell} testid="periods"
        columns=${periodRows.some((r) => r.scale) ? [...PERIODS_COLUMNS, "scale"] : PERIODS_COLUMNS} rows=${periodRows} filename="period-comparison"
        summary=${`${label(chosen.metric[0] || "metric")} of ${picked.first} against ${picked.second} across ${compare.rows.length} segments`} />` : none}`
    : entries.length ? html`<${ChartFrame} key="series" ...${frame} build=${build} onPick=${openAlerts}
      columns=${columnsFor(SERIES_COLUMNS, tableRows)} rows=${tableRows} filename="series"
      summary=${`Series chart of ${chosen.column} ${entries.map((e) => e.name).join(", ")}: ${entries[0].points.length} periods`} />
      ${last ? html`<p class="subtle" data-test="latest-reading">Latest reading, period ${periodOf(last)}: <strong title=${exact(last.value, besides(last))}>${figure(last.value, besides(last))}</strong>${", "}<strong class=${tone(lightOf(last)) ? "ink-" + tone(lightOf(last)) : null}>${saysOf(last)}</strong>${last.scale && !last.unjudged ? ` (measured ${figure(last.measured_value)})` : ""}${run.n ? `, ${atLeast(run.n, run.open)} judged ${run.n === 1 ? "period" : "periods"} in a row outside green` : ""}.
        Press a point to open its alerts.</p>` : null}` : none}
  </${Block}></div>
  ${period ? html`<aside class="split-side" aria-label="Latest period">
    <${Incident} points=${points} period=${period} alerts=${alerts} metric=${chosen.metric[0]} column=${chosen.column} onOpenAlerts=${onOpenAlerts}
      compare=${() => { setView("periods"); setAsTable(false); }} />
    ${kind === "stability" ? html`<${MarksCard} marks=${marks} openMarks=${openMarks} />` : null}</aside>` : null}</div>
  ${period ? html`<${Columns} kind=${kind} points=${points} period=${period} alerts=${alerts}
    pick=${(key, point) => { setView("series"); setAsTable(false);
      setFilter({ ...filter, ...(kind === "model" ? { version: [key] } : { column: key }), metric: [point.metric], segment: [point.segment || ""] }); }} />` : null}`;
}
