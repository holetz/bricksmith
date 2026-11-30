// The Series tab: the filters and a chart with axes, the trend band and the marked points (Apache ECharts, vendored).
import { html, useState, useEffect, useRef, useMemo } from "./lib.js";
import { Block } from "./ui.js";
import { label, periodOf, finite } from "./format.js";

const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const distinct = (points, field) => [...new Set(points.map((p) => p[field]).filter((v) => v))].sort();

function Chart({ points, metric, theme }) {
  const host = useRef(null);
  useEffect(() => {
    const echarts = window.echarts;
    if (!host.current || !echarts) return undefined;
    const chart = echarts.init(host.current, null, { renderer: "canvas" });
    const text = css("--text");
    const muted = css("--muted");
    const border = css("--border");
    const light = { red: css("--red"), yellow: css("--yellow"), green: css("--green") };
    const periods = points.map(periodOf);
    const num = (v) => (finite(v) ? Number(v) : null);
    const lower = points.map((p) => num(p.trend_lower));
    const upper = points.map((p) => num(p.trend_upper));
    const hasBand = points.some((p, i) => lower[i] !== null && upper[i] !== null);
    const band = hasBand ? [
      { name: "Band floor", type: "line", stack: "band", symbol: "none", silent: true, lineStyle: { opacity: 0 }, data: lower, tooltip: { show: false } },
      { name: "Trend band", type: "line", stack: "band", symbol: "none", silent: true, lineStyle: { opacity: 0 },
        areaStyle: { color: css("--band") }, tooltip: { show: false },
        data: points.map((p, i) => (lower[i] !== null && upper[i] !== null ? upper[i] - lower[i] : null)) },
    ] : [];
    chart.setOption({
      animation: false,
      aria: { enabled: true },
      grid: { left: 56, right: 24, top: 24, bottom: 48 },
      tooltip: {
        trigger: "item",
        formatter: (p) => echarts.format.encodeHTML(`${p.name}: ${p.value}${p.data.mark ? ` [${p.data.mark}]` : ""}`),
      },
      xAxis: { type: "category", data: periods, name: "Period", nameLocation: "middle", nameGap: 30,
        axisLabel: { color: muted }, axisLine: { lineStyle: { color: border } }, nameTextStyle: { color: muted } },
      yAxis: { type: "value", scale: true, name: label(metric || "value"), nameTextStyle: { color: muted },
        axisLabel: { color: muted }, splitLine: { lineStyle: { color: border } } },
      series: [
        ...band,
        { name: "Value", type: "line", data: points.map((p) => ({
          value: num(p.value), mark: p.mark || "",
          itemStyle: { color: light[p.light || p.status] || muted, borderColor: p.mark ? text : "transparent", borderWidth: p.mark ? 2 : 0 },
          symbolSize: p.mark ? 13 : 7,
        })), lineStyle: { color: text, width: 2 }, itemStyle: { color: text }, symbol: "circle" },
      ],
    });
    const resize = () => chart.resize();
    window.addEventListener("resize", resize);
    return () => { window.removeEventListener("resize", resize); chart.dispose(); };
  }, [points, metric, theme]);
  return html`<div ref=${host} class="chart" data-test="chart" role="img" aria-label="Series with trend band and marks"></div>`;
}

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
  return html`<${Block} title="Series" resource=${resource} testid="series">
    <div class="filters">${select("column")}${select("metric")}${select("segment", true)}</div>
    ${shown.length ? html`<${Chart} points=${shown} metric=${chosen.metric} theme=${theme} />`
      : html`<div class="empty">No point matches these filters.</div>`}
  </${Block}>`;
}
