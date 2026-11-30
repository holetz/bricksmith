// The Series tab: the filters and the rich series chart (Apache ECharts, vendored).
import { html, useState, useMemo } from "./lib.js";
import { Block } from "./ui.js";
import { Chart } from "./charts/core.js";
import { seriesOption } from "./charts/series-chart.js";
import { label } from "./format.js";

const distinct = (points, field) => [...new Set(points.map((p) => p[field]).filter((v) => v))].sort();

export function SeriesTab({ resource, theme }) {
  const [filter, setFilter] = useState({ column: "", metric: "", segment: "" });
  const points = resource.data || [];
  const options = useMemo(() => ({
    column: distinct(points, "column"), metric: distinct(points, "metric"), segment: distinct(points, "segment"),
  }), [points]);
  const chosen = {
    column: options.column.includes(filter.column) ? filter.column : options.column[0] || "",
    metric: options.metric.includes(filter.metric) ? filter.metric : options.metric[0] || "",
    segment: options.segment.includes(filter.segment) ? filter.segment : "",
  };
  const shown = points.filter((p) =>
    (!chosen.column || p.column === chosen.column) && (!chosen.metric || p.metric === chosen.metric)
    && (p.segment || "") === chosen.segment);
  const select = (name, all) => html`<label class="field"><span>${label(name)}</span>
    <select value=${chosen[name]} onChange=${(e) => setFilter({ ...chosen, [name]: e.target.value })} data-test=${"filter-" + name}>
      ${all ? html`<option value="">(all)</option>` : null}
      ${options[name].map((v) => html`<option value=${v}>${v}</option>`)}
    </select></label>`;
  const entries = useMemo(() => [{ name: label(chosen.metric || "value"), points: shown }],
    [shown.length, chosen.column, chosen.metric, chosen.segment, resource.data]);
  const build = useMemo(() => (t) => seriesOption(entries, chosen.metric, t), [entries]);
  return html`<${Block} title="Series" resource=${resource} testid="series">
    <div class="filters">${select("column")}${select("metric")}${select("segment", true)}</div>
    ${shown.length ? html`<${Chart} build=${build} theme=${theme} tall=${true}
      summary=${`Series of ${chosen.column} ${chosen.metric}: ${shown.length} periods with limits, trend band and marks`} />`
      : html`<div class="empty">No point matches these filters.</div>`}
  </${Block}>`;
}
