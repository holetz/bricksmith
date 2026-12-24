// The series chart: axes, the value line with points coloured by light, limits as dashed lines, the trend band as a
// shaded area, marks as labelled pins, tooltips, zoom with a range slider and a legend that toggles each element.
import { label, periodOf, finite } from "../format.js";

const num = (v) => (finite(v) ? Number(v) : null);
const SAMPLE_ABOVE = 500;

const line = (name, color, data, extra) => ({
  name, type: "line", data, symbol: "none", silent: true, lineStyle: { color, type: "dashed", width: 1.5 },
  itemStyle: { color }, sampling: data.length > SAMPLE_ABOVE ? "lttb" : undefined, ...extra,
});

// `entries` is `[{ name, points }]`: one entry draws the rich view (limits, band, marks); several draw one line each.
// `overlay` (optional) is `{ limits: { green, red } | null, changed: Set<period> }`: a proposal's limits drawn beside the current ones and
// a ring around the points whose light the proposal would change.
export function seriesOption(entries, metric, t, overlay) {
  const lightColor = (p) => t[p.light || p.status] || t.muted;
  const periods = [...new Set(entries.flatMap((e) => e.points.map(periodOf)))].sort();
  const at = (e) => { const by = new Map(e.points.map((p) => [periodOf(p), p])); return periods.map((x) => by.get(x)); };
  const rich = entries.length === 1;
  const series = [];
  const legend = [];
  const cells = entries.map(at);
  if (rich) {
    const [cell] = cells;
    const get = (field) => cell.map((p) => (p ? num(p[field]) : null));
    const lower = get("trend_lower");
    const upper = get("trend_upper");
    if (lower.some((v, i) => v !== null && upper[i] !== null)) {
      series.push({ name: "Band floor", type: "line", stack: "band", symbol: "none", silent: true, lineStyle: { opacity: 0 }, data: lower, tooltip: { show: false } });
      series.push({ name: "Trend band", type: "line", stack: "band", symbol: "none", silent: true, lineStyle: { opacity: 0 },
        itemStyle: { color: t.band }, areaStyle: { color: t.band, opacity: 0.55 }, data: lower.map((v, i) => (v !== null && upper[i] !== null ? upper[i] - v : null)) });
      legend.push("Trend band");
    }
    const green = get("green_limit");
    const red = get("red_limit");
    if (green.some((v) => v !== null)) { series.push(line("Green limit", t.green, green)); legend.push("Green limit"); }
    if (red.some((v) => v !== null)) { series.push(line("Red limit", t.red, red)); legend.push("Red limit"); }
  }
  if (rich && overlay) {
    const [cell] = cells;
    const flat = (v) => periods.map(() => v);
    if (overlay.limits) {
      const dotted = { lineStyle: { color: t.accent, type: "dotted", width: 2 }, itemStyle: { color: t.accent } };
      series.push(line("Proposed green limit", t.accent, flat(overlay.limits.green), dotted));
      series.push(line("Proposed red limit", t.accent, flat(overlay.limits.red), dotted));
      legend.push("Proposed green limit", "Proposed red limit");
    }
    const hits = periods.map((x, i) => (overlay.changed.has(x) && cell[i] && num(cell[i].value) !== null ? [x, num(cell[i].value)] : null)).filter(Boolean);
    series.push({ name: "Changed by proposal", type: "scatter", data: hits, symbol: "circle", symbolSize: 20, silent: true,
      itemStyle: { color: "transparent", borderColor: t.accent, borderWidth: 3 } });
    legend.push("Changed by proposal");
  }
  entries.forEach((entry, index) => {
    const color = rich ? t.text : t.series[index % t.series.length];
    const data = cells[index].map((p) => (p ? {
      value: num(p.value), point: p,
      itemStyle: rich ? { color: lightColor(p), borderColor: p.mark ? t.text : "transparent", borderWidth: p.mark ? 2 : 0 } : undefined,
      symbolSize: rich ? (p.mark || p.light === "red" ? 13 : 8) : 6,
    } : { value: null }));
    const marks = rich ? cells[index].map((p, i) => (p && p.mark && num(p.value) !== null
      ? { name: p.mark, coord: [periods[i], num(p.value)], value: p.mark } : null)).filter(Boolean) : [];
    series.push({
      name: entry.name, type: "line", data, symbol: "circle", connectNulls: false,
      lineStyle: { color, width: 2 }, itemStyle: { color },
      sampling: data.length > SAMPLE_ABOVE ? "lttb" : undefined,
      markPoint: marks.length ? { symbol: "roundRect", symbolOffset: [0, -24], itemStyle: { color: t.accent },
        label: { color: t.accentText, formatter: "{c}", fontSize: 10 },
        data: marks.map((m) => ({ ...m, symbolSize: [Math.max(40, String(m.name).length * 7 + 16), 22] })) } : undefined,
    });
    legend.unshift(entry.name);
  });
  return {
    animation: false,
    color: t.series,
    legend: { type: "scroll", data: legend, left: 0, right: 0, bottom: 0, itemWidth: 18, itemGap: 18, textStyle: { color: t.muted, fontSize: 12 }, inactiveColor: t.border },
    grid: { left: 52, right: 16, top: 34, bottom: 108 },
    tooltip: {
      trigger: "axis",
      formatter: (params) => {
        const echarts = window.echarts;
        const esc = (v) => echarts.format.encodeHTML(String(v));
        const rows = [`<b>${esc(params[0].axisValue)}</b>`];
        params.filter((p) => p.data && p.data.point).forEach((p) => {
          const pt = p.data.point;
          rows.push(`${esc(p.seriesName)}: <b>${esc(finite(pt.value) ? pt.value : "no data")}</b>`);
          rows.push(...scaleLines(pt).map(esc));
          if (rich) {
            if (finite(pt.green_limit)) rows.push(`Green limit: ${esc(pt.green_limit)}`);
            if (finite(pt.red_limit)) rows.push(`Red limit: ${esc(pt.red_limit)}`);
            if (pt.light || pt.status) rows.push(`Light: ${esc(String(pt.light || pt.status).replace(/_/g, " "))}`);
            if (pt.mark) rows.push(`Mark: ${esc(pt.mark)}`);
            if (pt.action) rows.push(`Action: ${esc(pt.action)}`);
          }
        });
        return rows.join("<br/>");
      },
    },
    xAxis: { type: "category", data: periods, name: "Period", nameLocation: "middle", nameGap: 30,
      axisLabel: { color: t.muted }, axisLine: { lineStyle: { color: t.border } }, nameTextStyle: { color: t.muted } },
    yAxis: { type: "value", scale: true, name: label(metric || "value"), nameTextStyle: { color: t.muted },
      axisLabel: { color: t.muted }, splitLine: { lineStyle: { color: t.border } } },
    dataZoom: [{ type: "inside" }, { type: "slider", height: 16, bottom: 34, borderColor: t.border, textStyle: { color: t.muted }, showDataShadow: true,
      backgroundColor: t.surface2, fillerColor: t.band, dataBackground: { lineStyle: { color: t.muted }, areaStyle: { color: t.border } },
      selectedDataBackground: { lineStyle: { color: t.accent }, areaStyle: { color: t.band } } }],
    series,
  };
}

// What a point says of its scale, one text per line: its value is the judged one, or its limits judge another.
export const scaleLines = (p) => (!p.scale ? [] : p.unjudged ? [`As measured; the limits judge the ${p.scale}`]
  : [`Scale: ${p.scale}`, `Measured: ${finite(p.measured_value) ? p.measured_value : "no data"}`]);

// The rows a series view shows as a table and exports as CSV.
export const SERIES_COLUMNS = ["series", "time_period", "column", "metric", "segment", "value", "green_limit", "red_limit",
  "trend_lower", "trend_upper", "light", "mark", "action"];
// The columns of some rows: the measured value and the scale join them when a value is not the measured one.
export const columnsFor = (columns, rows) => (rows.some((r) => r.scale) ? [...columns, "measured_value", "scale"] : columns);
export function seriesRows(entries) {
  return entries.flatMap((e) => e.points.map((p) => ({ ...p, series: e.name, time_period: periodOf(p), light: p.light || p.status || "" })));
}
