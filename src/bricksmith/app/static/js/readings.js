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
// The points as they are drawn beside their limits, series by series, so that one line never mixes two scales. When every
// value a limit of another scale judged was stored, the points carry it, with the measured one in `measured_value`; else they
// stay as measured and lose the limits that did not judge them (`unjudged`). The trend band is of the measured value, so it
// goes with it. `raw` is the point as it was read; a point on its own scale comes back as it is.
const SERIES = ["column", "metric", "segment", "model_version"];
export function scaled(points, asMeasured) {
  if (!points.some(scaleOf)) return points;
  const groups = new Map();
  points.forEach((p) => {
    const key = SERIES.map((f) => p[f] || "").join("\u0000");
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(p);
  });
  const judged = new Map([...groups].map(([key, mine]) => {
    const ruled = mine.filter((p) => ruleOf(p) !== "no rule");
    const one = new Set(ruled.map(scaleOf)).size === 1 && ruled.every((p) => !measured(p.value) || judgedOf(p));
    return [key, !asMeasured && one ? scaleOf(ruled[0]) : ""];
  }));
  return points.map((p) => {
    const scale = judged.get(SERIES.map((f) => p[f] || "").join("\u0000"));
    if (scale) {
      return { ...p, value: measured(p.value) && measured(p.compared_value) ? p.compared_value : null, measured_value: p.value, scale, raw: p,
        trend_lower: null, trend_upper: null, trend_expected: null };
    }
    return scaleOf(p) ? { ...p, green_limit: null, red_limit: null, measured_value: p.value, scale: scaleOf(p), unjudged: true, raw: p } : p;
  });
}
// What a drawn series says of its scale, in words; "" when its limits judge the measured value.
export function scaleNote(points) {
  const said = points.filter((p) => p.scale).pop();
  if (!said) return "";
  return said.unjudged ? `As measured. The limits judge the ${said.scale}, so they are not drawn beside these values.`
    : `Values and limits are the ${said.scale}. The measured value is in the table and beside each point.`;
}
export const nameOf = (p) => label(p.metric || "value");
