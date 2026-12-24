// Readable labels, local dates and the status vocabulary: the page never shows a raw field name or an ISO stamp.
export const LABELS = {
  monitor: "Monitor", name: "Name", version: "Version", status: "Status", period: "Latest period",
  open_alerts: "Open alerts", red: "Red", yellow: "Yellow", errors: "Errors", last_run: "Last run",
  alert_id: "Alert", severity: "Severity", effective_state: "Effective state", state: "State", action: "Decision",
  valid_until: "Valid until", message: "Message", started_at: "Started", finished_at: "Finished", gate: "Gate",
  latest_period: "Latest period", mark: "Mark", reason: "Reason", author: "Author", kind: "Kind", key: "Key",
  body: "Value", effective_from: "Effective from", change_id: "Change", direction: "Direction",
  measured_value: "Measured value", scale: "Scale", created_at: "Created", pending: "Pending", domain: "Domain", criticality: "Criticality", owner: "Owner",
};

export const label = (column) =>
  LABELS[column] || column.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());

const DATE_TIME = new Set(["started_at", "finished_at", "created_at", "last_run"]);
const DATE_ONLY = new Set(["valid_until", "effective_from"]);
const STATUS = new Set(["status", "light", "severity", "effective_state", "state"]);
const NUMBER = new Set(["open_alerts", "red", "yellow", "errors"]);
const LONG = new Set(["message", "reason"]);
const MEASURE = new Set(["value", "measured_value", "green_limit", "red_limit", "trend_lower", "trend_upper", "first", "second", "difference"]);

export const isDateTime = (column) => DATE_TIME.has(column);
export const isDateOnly = (column) => DATE_ONLY.has(column);
export const isStatus = (column) => STATUS.has(column);
export const isNumber = (column) => NUMBER.has(column);
export const isLong = (column) => LONG.has(column);
export const isMeasure = (column) => MEASURE.has(column);

const empty = (value) => value === null || value === undefined || value === "";
const DAY = /^\d{4}-\d{2}-\d{2}$/;

// A timestamp in the browser's locale and time zone; the ISO value stays available as the tooltip. A bare calendar day
// has no time to convert: read as midnight UTC, it would show the day before to a reader west of Greenwich.
export function localDateTime(iso) {
  if (DAY.test(String(iso))) return localDate(iso);
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? String(iso) : date.toLocaleString();
}

// A calendar day as the locale writes it, without shifting it by the time zone.
export function localDate(day) {
  const date = new Date(String(day).slice(0, 10) + "T00:00:00Z");
  return Number.isNaN(date.getTime()) ? String(day) : date.toLocaleDateString(undefined, { timeZone: "UTC" });
}

// "3 min ago", "5 h ago", "2 d ago" from an ISO time; "" when it is none.
export function ago(iso) {
  const at = Date.parse(iso || "");
  if (Number.isNaN(at)) return "";
  const s = Math.max(0, Math.round((Date.now() - at) / 1000));
  if (s < 90) return `${s} s ago`;
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 172_800) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86_400)} d ago`;
}

export const plural = (n, one, many = one + "s") => `${n} ${Number(n) === 1 ? one : many}`;

export function show(column, value) {
  if (empty(value)) return "";
  if (isDateTime(column)) return localDateTime(value);
  if (isDateOnly(column)) return localDate(value);
  return String(value);
}

const TONES = {
  red: "red", yellow: "yellow", green: "green", critical: "red", high: "red", warning: "yellow", medium: "yellow",
  open: "red", ok: "green", success: "green", closed: "green", pending: "pending",
};
// The one vocabulary of a light, whichever monitor wrote it: the word carries the meaning, the colour repeats it.
const WORDS = { red: "Critical", yellow: "Attention", warning: "Attention", green: "Up to date", no_rule: "No rule", no_data: "No data" };

export const tone = (value) => TONES[String(value).toLowerCase()] || "";
export const words = (value) =>
  WORDS[String(value).toLowerCase()] || String(value).replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());

// A period of any monitor's series point.
export const periodOf = (point) => point.period ?? point.monitoring_period;
export const finite = (value) => !empty(value) && Number.isFinite(Number(value));

// How a number is written, in one place, with the decimal point the charts and the exports use:
// - an integer is exact, so a count is never rounded;
// - another value has 4 significant digits and its whole integer part, or as many more digits as it takes to tell it apart
//   from the numbers `beside` it (the limits it is read against): two different numbers never read the same;
// - what is missing is a dash, and only zero reads 0.
// `exact` is the tooltip that goes with a text shorter than its value.
const DIGITS = 4;
const ALL_DIGITS = 17; // enough to write any two different doubles apart
export const measured = (value) => !empty(value) && !Number.isNaN(Number(value));
function written(n, digits) {
  if (!Number.isFinite(n)) return n > 0 ? "∞" : "-∞";
  if (Number.isInteger(n)) return (n + 0).toLocaleString("en");
  if (Math.abs(n) < 1e-6) return String(Number(n.toPrecision(digits)));
  const whole = String(Math.trunc(Math.abs(n))).length;
  return n.toLocaleString("en", { maximumSignificantDigits: Math.max(digits, whole) });
}
export function figure(value, beside = []) {
  if (!measured(value)) return "—";
  const all = [...new Set([value, ...beside].filter(measured).map(Number))];
  let digits = DIGITS;
  while (digits < ALL_DIGITS && new Set(all.map((n) => written(n, digits))).size < all.length) digits += 1;
  return written(Number(value), digits);
}
export const exact = (value, beside) =>
  (measured(value) && figure(value, beside).replace(/,/g, "") !== String(Number(value)) ? String(value) : null);
// A count of a part of what there is: a floor, and a floor of zero proves nothing.
export const atLeast = (n, floor) => (!floor ? n : n ? `at least ${n}` : "—");
