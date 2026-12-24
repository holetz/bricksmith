// The heatmap: the light of each column (or segment) in each period for one metric, so the analyst sees where
// instability concentrates. A cell holds the worst light of the points it aggregates; a click opens that series.
import { periodOf } from "../format.js";
import { scaleLines } from "./series-chart.js";

const RANK = { red: 3, yellow: 2, green: 1 };
export const OVERALL = "(overall)";
const lightOf = (p) => p.light || p.status || "";
const rank = (p) => RANK[lightOf(p)] || 0;

// `points` are already limited to one metric (and one column when the rows are segments).
export function heatmapModel(points, by) {
  const rowOf = by === "segment" ? (p) => p.segment || "" : (p) => p.column || "";
  const name = (row) => row || (by === "segment" ? OVERALL : "(all)");
  const rows = [...new Set(points.map(rowOf))].sort();
  const periods = [...new Set(points.map(periodOf))].sort();
  const worst = new Map();
  for (const p of points) {
    const key = rowOf(p) + "\u0000" + periodOf(p);
    const old = worst.get(key);
    if (!old || rank(p) > rank(old)) worst.set(key, p);
  }
  const cells = [];
  rows.forEach((row, y) => periods.forEach((period, x) => {
    const point = worst.get(row + "\u0000" + period);
    if (point) cells.push({ x, y, row, period, light: lightOf(point), rank: rank(point), point });
  }));
  return { rows: rows.map(name), keys: rows, periods, cells };
}

const SYMBOL = { 3: "▲", 2: "◆", 1: "●", 0: "" };

export function heatmapOption(model, t) {
  const colour = { 0: t.surface2, 1: t.green, 2: t.yellow, 3: t.red };
  return {
    animation: false,
    grid: { left: 110, right: 24, top: 16, bottom: 88 },
    tooltip: {
      formatter: (p) => {
        const esc = (v) => window.echarts.format.encodeHTML(String(v));
        const { cell } = p.data;
        return `<b>${esc(model.rows[cell.y])}</b> · ${esc(cell.period)}<br/>Light: ${esc((cell.light || "no rule").replace(/_/g, " "))}<br/>Value: ${esc(cell.point.value ?? "no data")}`
          + scaleLines(cell.point).map((text) => `<br/>${esc(text)}`).join("");
      },
    },
    xAxis: { type: "category", data: model.periods, name: "Period", nameLocation: "middle", nameGap: 30, splitArea: { show: true },
      axisLabel: { color: t.muted }, nameTextStyle: { color: t.muted } },
    yAxis: { type: "category", data: model.rows, inverse: true, splitArea: { show: true }, axisLabel: { color: t.muted } },
    visualMap: {
      type: "piecewise", orient: "horizontal", left: "center", bottom: 0, dimension: 2, textStyle: { color: t.text },
      pieces: [{ value: 3, label: "▲ Critical", color: colour[3] }, { value: 2, label: "◆ Attention", color: colour[2] },
        { value: 1, label: "● Up to date", color: colour[1] }, { value: 0, label: "Not judged", color: colour[0] }],
    },
    series: [{
      name: "Light", type: "heatmap",
      data: model.cells.map((c) => ({ value: [c.x, c.y, c.rank], cell: c, label: { color: c.rank === 3 ? t.onRed : t.onLight } })),
      label: { show: true, fontSize: 12, formatter: (p) => SYMBOL[p.value[2]] },
      itemStyle: { borderColor: t.surface, borderWidth: 2 },
      emphasis: { itemStyle: { borderColor: t.text, borderWidth: 2 } },
    }],
  };
}

export const HEATMAP_COLUMNS = ["row", "time_period", "light", "value"];
export const heatmapRows = (model) => model.cells.map((c) => ({
  row: model.rows[c.y], time_period: c.period, light: c.light, value: c.point.value ?? "",
  ...(c.point.scale ? { measured_value: c.point.measured_value ?? "", scale: c.point.scale } : {}),
}));
