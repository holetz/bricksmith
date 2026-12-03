// The Series tab: filters and the rich series chart (Apache ECharts, vendored). One selection draws the full view with
// limits, trend band and marks; several segments, metrics or versions draw one line each.
import { html, useState, useMemo } from "./lib.js";
import { Block } from "./ui.js";
import { ChartFrame } from "./charts/core.js";
import { MultiSelect } from "./charts/filters.js";
import { seriesOption, seriesRows, SERIES_COLUMNS } from "./charts/series-chart.js";
import { periodsModel, periodsOption, periodsOf, periodsRows, PERIODS_COLUMNS } from "./charts/periods.js";
import { heatmapModel, heatmapOption, heatmapRows, HEATMAP_COLUMNS, OVERALL } from "./charts/heatmap.js";
import { label, periodOf } from "./format.js";

const distinct = (points, field) => [...new Set(points.map((p) => p[field] ?? "").filter((v) => v !== ""))].sort(
  (a, b) => String(a).localeCompare(String(b), undefined, { numeric: true }));
const VIEWS = [["series", "Series"], ["heatmap", "Heatmap"], ["periods", "Period comparison"]];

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

export function SeriesTab({ resource, theme, onOpenAlerts }) {
  const [filter, setFilter] = useState({});
  const [view, setView] = useState("series");
  const [rowsBy, setRowsBy] = useState("column");
  const [pair, setPair] = useState({ first: "", second: "" });
  const points = resource.data || [];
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
  };

  const columns = html`<label class="field"><span>${label("column")}</span>
    <select value=${chosen.column} onChange=${(e) => set("column")(e.target.value)} data-test="filter-column">
      ${options.column.map((o) => html`<option value=${o.value}>${o.text}</option>`)}
    </select></label>`;
  const multi = (name, title) => html`<${MultiSelect} name=${name} title=${title} options=${options[name]}
    selected=${chosen[name]} onChange=${set(name)} />`;
  return html`<${Block} title="Series" resource=${resource} testid="series">
    <div class="filters">${options.column.length ? columns : null}${multi("metric", "Metrics")}${multi("segment", "Segments")}
      ${options.version.length > 1 ? multi("version", "Versions") : null}</div>
    <div class="views" role="group" aria-label="Chart view">${VIEWS.map(([id, text]) => html`<button type="button" class="btn"
      aria-pressed=${view === id} data-test=${"view-" + id} onClick=${() => setView(id)}>${text}</button>`)}</div>
    ${view === "heatmap" ? html`<div class="filters"><label class="field"><span>Rows by</span>
      <select value=${rowsBy} onChange=${(e) => setRowsBy(e.target.value)} data-test="heatmap-rows">
        <option value="column">Column</option><option value="segment">Segment</option></select></label></div>
      ${model.cells.length ? html`<${ChartFrame} build=${buildHeat} theme=${theme} onPick=${openCell} testid="heatmap" tall=${true}
        columns=${HEATMAP_COLUMNS} rows=${heatRows} filename="heatmap"
        summary=${`Heatmap of the ${label(chosen.metric[0] || "metric")} light: ${model.rows.length} rows by ${model.periods.length} periods`} />`
        : html`<div class="empty">No point matches these filters.</div>`}`
    : view === "periods" ? html`<div class="filters">${["first", "second"].map((which) => html`<label class="field">
      <span>${which === "first" ? "Compare" : "With"}</span><select value=${picked[which]} data-test=${"periods-" + which}
        onChange=${(e) => setPair({ ...picked, [which]: e.target.value })}>
        ${allPeriods.map((v) => html`<option value=${v}>${v}</option>`)}</select></label>`)}</div>
      ${compare.rows.length ? html`<${ChartFrame} build=${buildPeriods} theme=${theme} onPick=${openCell} testid="periods" tall=${true}
        columns=${PERIODS_COLUMNS} rows=${periodRows} filename="period-comparison"
        summary=${`${label(chosen.metric[0] || "metric")} of ${picked.first} against ${picked.second} across ${compare.rows.length} segments`} />`
        : html`<div class="empty">No point matches these filters.</div>`}`
    : entries.length ? html`<${ChartFrame} build=${build} theme=${theme} tall=${true} onPick=${openAlerts}
      columns=${SERIES_COLUMNS} rows=${tableRows} filename="series"
      summary=${`Series chart of ${chosen.column} ${entries.map((e) => e.name).join(", ")}: ${entries[0].points.length} periods`} />`
      : html`<div class="empty">No point matches these filters.</div>`}
  </${Block}>`;
}
