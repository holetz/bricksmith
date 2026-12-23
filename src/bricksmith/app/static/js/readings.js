// What the latest period of a series says: the worst light, the readings of a column and the rule behind them, as pure
// functions over the points the series route already sends.
import { periodOf, tone, figure, label } from "./format.js";

const RANK = { red: 3, yellow: 2, green: 1 };
export const rank = (light) => RANK[tone(light)] || 0;
export const lightOf = (point) => point.light || point.status || "";

export const latestPeriod = (points) => points.reduce((last, p) => (String(periodOf(p)) > last ? String(periodOf(p)) : last), "");
export const at = (points, period) => points.filter((p) => String(periodOf(p)) === period);

// The worst of some points; the whole table (no segment) wins a tie, so a reading names the broadest cause.
export const worst = (points) => points.reduce((best, p) => {
  if (!best || rank(lightOf(p)) > rank(lightOf(best))) return p;
  return rank(lightOf(p)) === rank(lightOf(best)) && best.segment && !p.segment ? p : best;
}, null);

// One point per value of `field`, each the worst of its own, worst first.
export function worstBy(points, field) {
  const groups = new Map();
  points.forEach((p) => {
    const key = p[field] || "";
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(p);
  });
  return [...groups.entries()].map(([key, mine]) => ({ key, point: worst(mine) }))
    .sort((a, b) => rank(lightOf(b.point)) - rank(lightOf(a.point)) || a.key.localeCompare(b.key));
}

// The points of one series: same column, metric, segment and version, in period order.
export const sameSeries = (points, one) => points.filter((p) => ["column", "metric", "segment", "model_version"]
  .every((f) => (p[f] || "") === (one[f] || ""))).sort((a, b) => String(periodOf(a)).localeCompare(String(periodOf(b))));

// How many periods in a row, up to the latest, were not green.
export function streak(series) {
  let n = 0;
  for (let i = series.length - 1; i >= 0 && rank(lightOf(series[i])) > 1; i -= 1) n += 1;
  return n;
}

const known = (v) => v !== null && v !== undefined && v !== "";
export const falling = (p) => p.direction === "lower" || (p.direction !== "higher" && known(p.green_limit) && known(p.red_limit)
  && Number(p.red_limit) < Number(p.green_limit));
// The rule of a point in words.
export function ruleOf(p) {
  if (!known(p.red_limit) && !known(p.green_limit)) return "no rule";
  const [good, bad] = p.direction === "both" ? ["within", "beyond"] : falling(p) ? ["from", "below"] : ["up to", "above"];
  return [known(p.green_limit) ? `green ${good} ${figure(p.green_limit)}` : "", known(p.red_limit) ? `red ${bad} ${figure(p.red_limit)}` : ""]
    .filter(Boolean).join(" · ");
}
export const redRule = (p) => (known(p.red_limit) ? `red ${p.direction === "both" ? "beyond" : falling(p) ? "below" : "above"} ${figure(p.red_limit)}` : "no rule");
export const nameOf = (p) => label(p.metric || "value");
