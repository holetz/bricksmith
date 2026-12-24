// The period comparison: two periods side by side for one column and metric across segments (or versions), with the
// difference between them.
import { periodOf, finite } from "../format.js";
import { OVERALL } from "./heatmap.js";
import { scaleLines } from "./series-chart.js";

export const periodsOf = (points) => [...new Set(points.map(periodOf))].sort();

const num = (v) => (finite(v) ? Number(v) : null);
const round = (v) => Number(v.toPrecision(12)); // drops the noise of the subtraction, never a small difference

// `points` are limited to one column and metric; each segment (and model version) is one pair of bars.
export function periodsModel(points, first, second) {
  const keyOf = (p) => [p.segment || "", p.model_version || ""];
  const groups = new Map();
  for (const p of points) {
    const [segment, version] = keyOf(p);
    const key = segment + "\u0000" + version;
    if (!groups.has(key)) groups.set(key, { segment, version, name: [segment || OVERALL, version ? "v" + version : ""].filter(Boolean).join(" · ") });
    const entry = groups.get(key);
    if (periodOf(p) === first) entry.a = p;
    if (periodOf(p) === second) entry.b = p;
  }
  const rows = [...groups.values()].sort((x, y) => x.name.localeCompare(y.name)).map((g) => {
    const a = g.a ? num(g.a.value) : null;
    const b = g.b ? num(g.b.value) : null;
    return { name: g.name, point: g.a || g.b, a, b, diff: a !== null && b !== null ? round(b - a) : null };
  });
  return { rows, first, second };
}

const sign = (v) => (v === null ? "n/a" : (v > 0 ? "+" : "") + v);

export function periodsOption(model, t) {
  const bar = (name, field, color) => ({
    name, type: "bar", barMaxWidth: 36, itemStyle: { color },
    data: model.rows.map((r) => ({ value: r[field], point: r.point })),
    label: field === "b" ? { show: true, position: "top", color: t.text, formatter: (p) => "Δ " + sign(model.rows[p.dataIndex].diff) } : undefined,
  });
  return {
    animation: false,
    color: t.series,
    legend: { data: [model.first, model.second], left: 0, bottom: 0, textStyle: { color: t.muted, fontSize: 12 } },
    grid: { left: 52, right: 16, top: 34, bottom: 64 },
    tooltip: {
      trigger: "axis", axisPointer: { type: "shadow" },
      formatter: (params) => {
        const esc = (v) => window.echarts.format.encodeHTML(String(v));
        const row = model.rows[params[0].dataIndex];
        return [`<b>${esc(row.name)}</b>`, `${esc(model.first)}: ${esc(row.a ?? "n/a")}`, `${esc(model.second)}: ${esc(row.b ?? "n/a")}`,
          `Difference: <b>${esc(sign(row.diff))}</b>`, ...(row.point.scale ? [esc(scaleLines(row.point)[0])] : [])].join("<br/>");
      },
    },
    xAxis: { type: "category", data: model.rows.map((r) => r.name), axisLabel: { color: t.muted }, axisLine: { lineStyle: { color: t.border } } },
    yAxis: { type: "value", axisLabel: { color: t.muted }, splitLine: { lineStyle: { color: t.border } } },
    series: [bar(model.first, "a", t.series[0]), bar(model.second, "b", t.series[1])],
  };
}

export const PERIODS_COLUMNS = ["segment", "first", "second", "difference"];
export const periodsRows = (model) => model.rows.map((r) => ({
  segment: r.name, first: r.a ?? "", second: r.b ?? "", difference: r.diff ?? "",
  ...(r.point.scale ? { scale: r.point.unjudged ? "as measured" : r.point.scale } : {}),
}));
