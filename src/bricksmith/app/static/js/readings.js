// What the latest period of a series says: the worst light, the readings of a column and the rule behind them, as pure
// functions over the points the series route already sends.
import { periodOf, tone, figure, measured, label, words } from "./format.js";

const RANK = { red: 3, yellow: 2, green: 1 };
export const rank = (light) => RANK[tone(light)] || 0;
export const lightOf = (point) => point.light || point.status || "";
// The numbers a reading is shown among: its value and the limits that judge it.
export const besides = (p) => [p.value, p.green_limit, p.red_limit];
// The light of a reading in words. Only a green light is "inside green": no rule and no data are not good news.
const SAYS = { red: "in red", yellow: "in yellow", green: "inside green" };
export const saysOf = (p) => (measured(p.value) ? SAYS[tone(lightOf(p))] || words(lightOf(p) || "no_rule").toLowerCase() : "no data");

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

// How many judged periods in a row, up to the latest, were not green: a period with no rule or no data is not counted and
// does not end the run. `open` says that the run reaches the start of a series whose older periods were left out.
export function streak(series, cut) {
  const judged = series.filter((p) => rank(lightOf(p)) > 0);
  let n = 0;
  while (n < judged.length && rank(lightOf(judged[judged.length - 1 - n])) > 1) n += 1;
  return { n, judged: judged.length > 0, open: Boolean(cut) && n > 0 && n === judged.length };
}

const known = (v) => v !== null && v !== undefined && v !== "";
export const falling = (p) => p.direction === "lower" || (p.direction !== "higher" && known(p.green_limit) && known(p.red_limit)
  && Number(p.red_limit) < Number(p.green_limit));
// The rule of a point in words; `write` writes its limits.
const beside = (p) => (v) => figure(v, besides(p));
export function ruleOf(p, write = beside(p)) {
  if (!known(p.red_limit) && !known(p.green_limit)) return "no rule";
  const [good, bad] = p.direction === "both" ? ["within", "beyond"] : falling(p) ? ["from", "below"] : ["up to", "above"];
  return [known(p.green_limit) ? `green ${good} ${write(p.green_limit)}` : "", known(p.red_limit) ? `red ${bad} ${write(p.red_limit)}` : ""]
    .filter(Boolean).join(" · ");
}
export const redRule = (p, write = beside(p)) => (known(p.red_limit) ? `red ${p.direction === "both" ? "beyond" : falling(p) ? "below" : "above"} ${write(p.red_limit)}` : "no rule");
// The scale the limits of a point judge on, in words; "" when they judge the measured value itself.
const SCALES = {
  relative: (p) => `relative change from ${words(p.limit_reference || "development").toLowerCase()}`,
  control: () => "standard deviations from the baseline mean",
};
export function scaleOf(p) {
  if (!p.limit_kind || p.limit_kind === "absolute" || ruleOf(p) === "no rule") return "";
  return SCALES[p.limit_kind] ? SCALES[p.limit_kind](p) : words(p.limit_kind).toLowerCase();
}
// The point with the value its limits judged in place of the measured one, or null when that value was not stored: the
// measured value and the limits are then on two scales and are not compared.
export const judgedOf = (p) => (!scaleOf(p) ? p : measured(p.compared_value) ? { ...p, value: p.compared_value } : null);
export const nameOf = (p) => label(p.metric || "value");
