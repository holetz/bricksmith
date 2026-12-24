// The alert queue as pure functions: facets, filters, sorting, grouping, the visible order and the bulk batches.
// No DOM here, so the rules can be read and tested apart from the page.

import { plural, words } from "./format.js";

// The server refuses a bulk decision of more than this many targets (`MAX_BULK` of the app's server module).
export const MAX_BULK = 200;

const SEVERITY = { red: 0, critical: 0, high: 0, yellow: 1, warning: 1, medium: 1, green: 2, low: 2 };

const has = (value) => value !== undefined && value !== null;

// The dataset or model an alert belongs to, and its column, metric, segment and period: the row's own fields, else the parts of its id
// (`<name>|<column>|<metric>|<period>` on a dataset, `<model>|<version>|<metric>|<period>` on a model).
export const entityOf = (row, kind) => String(row[kind === "stability" ? "dataset" : "model"] ?? "");

export function facets(row, kind) {
  const parts = String(row.alert_id || "").split("|");
  const stability = kind === "stability";
  return {
    entity: entityOf(row, kind),
    column: has(row.column) ? String(row.column) : stability && parts.length >= 4 ? parts[1] : "",
    metric: has(row.metric) ? String(row.metric) : parts.length >= 4 ? parts[2] : "",
    segment: has(row.segment) ? String(row.segment) : "",
    period: String(row.last_period ?? row.period ?? row.monitoring_period ?? (parts.length >= 4 ? parts[parts.length - 1] : "")),
  };
}

export const stateOf = (row) => String(row.effective_state ?? row.state ?? "");

export const NO_FILTER = { entity: "", severity: "", state: "", column: "", metric: "", segment: "", pending: "", search: "" };

// The distinct values a filter can offer, from the rows themselves.
export function options(rows, kind) {
  const out = { entity: new Set(), severity: new Set(), state: new Set(), column: new Set(), metric: new Set(), segment: new Set() };
  rows.forEach((row) => {
    const f = facets(row, kind);
    if (row.severity) out.severity.add(String(row.severity));
    if (stateOf(row)) out.state.add(stateOf(row));
    ["entity", "column", "metric", "segment"].forEach((key) => { if (f[key]) out[key].add(f[key]); });
  });
  return Object.fromEntries(Object.entries(out).map(([key, set]) => [key, [...set].sort()]));
}

export function applyFilters(rows, filter, kind) {
  const needle = (filter.search || "").trim().toLowerCase();
  return rows.filter((row) => {
    const f = facets(row, kind);
    return (!filter.entity || f.entity === filter.entity)
      && (!filter.severity || String(row.severity) === filter.severity)
      && (!filter.state || stateOf(row) === filter.state)
      && (!filter.column || f.column === filter.column)
      && (!filter.metric || f.metric === filter.metric)
      && (!filter.segment || f.segment === filter.segment)
      && (!filter.pending || Boolean(row.pending) === (filter.pending === "yes"))
      && (!needle || String(row.message || "").toLowerCase().includes(needle));
  });
}

const order = (column, a, b) => {
  if (column === "severity") return (SEVERITY[String(a).toLowerCase()] ?? 9) - (SEVERITY[String(b).toLowerCase()] ?? 9);
  const x = has(a) ? a : "";
  const y = has(b) ? b : "";
  if (x !== "" && y !== "" && Number.isFinite(Number(x)) && Number.isFinite(Number(y))) return Number(x) - Number(y);
  return String(x).localeCompare(String(y));
};

// A stable sort by one column; no column keeps the order of the read.
export function sortRows(rows, sort) {
  if (!sort.column) return rows;
  return rows.map((row, index) => [row, index])
    .sort(([a, i], [b, j]) => sort.dir * order(sort.column, a[sort.column], b[sort.column]) || i - j)
    .map(([row]) => row);
}

// Groups in key order (the empty key last, named "(none)"); no `by` is one group with no header.
export function groupRows(rows, by, kind) {
  if (!by) return [{ key: "", title: "", rows }];
  const groups = new Map();
  rows.forEach((row) => {
    const key = facets(row, kind)[by];
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(row);
  });
  return [...groups.entries()]
    .sort(([a], [b]) => (a === "" ? 1 : b === "" ? -1 : a.localeCompare(b)))
    .map(([key, list]) => ({ key, title: key || "(none)", rows: list }));
}

// The rows on screen, in order: collapsed groups contribute none. Cursor, ranges and `j`/`k` walk this list.
export function visibleRows(groups, collapsed, by) {
  return groups.flatMap((g) => (by && collapsed.has(g.key) ? [] : g.rows));
}

// The ids between two rows of an ordered list, both included; an unknown end is just the other one.
export function range(ordered, from, to) {
  const a = ordered.findIndex((r) => r.alert_id === from);
  const b = ordered.findIndex((r) => r.alert_id === to);
  if (a < 0 || b < 0) return b < 0 ? [] : [ordered[b].alert_id];
  return ordered.slice(Math.min(a, b), Math.max(a, b) + 1).map((r) => r.alert_id);
}

const TOLD = 3; // the alerts a message names one by one

const decided = (d) => `${words(d.action)}${d.resolution ? ` (${words(d.resolution)})` : ""} by ${d.author || "someone else"}`;

// What the answers of a write say of the decisions that were taken while it was written: who else decided, what, and which
// one counts now. Empty when nobody did.
export function toldOf(replies) {
  const met = replies.flatMap((r) => r.others || []);
  const unread = (replies.find((r) => r.others_unread) || {}).others_unread;
  const lines = met.slice(0, TOLD).map((o) => `${o.alert_id}: ${o.decisions.map(decided).join(", ")}. `
    + (o.yours ? "Your decision is the one that counts now." : `What counts now is ${decided(o.counts)}, not your decision.`));
  return [
    met.length ? `Your decision was written, and ${met.length === 1 ? "another decision on the same alert was" : `other decisions on ${met.length} of the alerts were`} written at the same time.` : "",
    ...lines, met.length > TOLD ? `And ${plural(met.length - TOLD, "alert")} more: open each one to read its timeline.` : "",
    unread ? `Your decision was written. It could not be read whether somebody else decided at the same time: ${unread}.` : "",
  ].filter(Boolean).join(" ");
}

export function batches(items, size = MAX_BULK) {
  const out = [];
  for (let at = 0; at < items.length; at += size) out.push(items.slice(at, at + size));
  return out;
}
