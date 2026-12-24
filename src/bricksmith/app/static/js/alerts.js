// The Alerts tab, a triage tool: sort, filter, search and group the queue; select by click, range or "all matching";
// decide through a sticky action bar bounded by the project's acceptance window; keyboard shortcuts; a side panel
// per alert; and decisions shown at once as pending, rolled back when the server refuses them. The detail shows it for
// one dataset or model (`name`); the overview for all of them (`across`), where each row names its own.
import { html, useState, useEffect, useRef, useMemo } from "./lib.js";
import { Badge, Icon, Stale, ok, pending } from "./ui.js";
import { api, addDays } from "./api.js";
import { exact, label, plural, show, words } from "./format.js";
import {
  NO_FILTER, MAX_BULK, facets, stateOf, options, applyFilters, entityOf, sortRows, groupRows, visibleRows, range, batches, toldOf,
} from "./queue.js";
import { useShortcuts, Help } from "./keys.js";
import { AlertPanel, titleOf } from "./panel.js";

// What the queue sorts by: the severity, the alert (its id), its state, its latest decision and its period.
const COLUMNS = ["severity", "entity", "alert_id", "effective_state", "action", "at"];
const HEADS = { alert_id: "Alert", effective_state: "State", at: "Period" };
const ENTITY = { stability: "Dataset", model: "Model" };
const ACTIONS = [["ignore", "Ignore"], ["snooze", "Snooze"], ["closed", "Close"], ["analysis", "In analysis"]];
const KEY_ACTION = { i: "ignore", s: "snooze", c: "closed", a: "analysis" };
const NOTHING = "pick an alert: click it, press x or tick it in the queue";

// Bound the end date to the decision: ignore up to the project maximum (pre-filled with its default), snooze up to
// its own maximum, and no date for a closure or an analysis; the resolution only for a closure.
function acceptanceWindow(policy, action) {
  if (!policy || (action !== "ignore" && action !== "snooze")) return null;
  const max = action === "snooze" ? policy.snooze_max_days : policy.ignore_max_days;
  return {
    min: policy.today, max: addDays(policy.today, max),
    value: action === "snooze" ? addDays(policy.today, 1) : policy.ignore_until,
  };
}

const withKey = (map, keys, value) => {
  const next = new Map(map);
  keys.forEach((key) => (value === undefined ? next.delete(key) : next.set(key, value)));
  return next;
};

export function AlertsTab({
  kind, name, resource, policy, policyError, selected, setSelected, reloadDecisions, onError, rows, actions, series, theme, openSeries, openRuns,
  across, panel = (props) => html`<${AlertPanel} ...${props} actions=${actions} series=${series} />`,
}) {
  const [filter, setFilter] = useState(NO_FILTER);
  const [sort, setSort] = useState({ column: "", dir: 1 });
  const [groupBy, setGroupBy] = useState("");
  const [collapsed, setCollapsed] = useState(new Set());
  const [cursor, setCursor] = useState("");
  const [anchor, setAnchor] = useState("");
  const [openId, setOpenId] = useState("");
  const [help, setHelp] = useState(false);
  const [action, setAction] = useState("ignore");
  const [until, setUntil] = useState("");
  const [version, setVersion] = useState(0);
  const [optimistic, setOptimistic] = useState(new Map());
  const [overrides, setOverrides] = useState(new Map());
  const [plan, setPlan] = useState(null);
  const [busy, setBusy] = useState(false);
  const written = useRef([]);
  const replies = useRef([]); // what the server answered to each batch of the decision
  const reasonRef = useRef(null);
  const searchRef = useRef(null);
  const bounds = acceptanceWindow(policy, action);
  // The end date starts at the policy default and is reset only by an action change or by bounds that no longer
  // contain it. It depends on the bound values, never on the policy object a refresh tick hands over.
  const boundsKey = bounds ? `${bounds.min}|${bounds.max}|${bounds.value}` : "";
  const lastAction = useRef(action);
  useEffect(() => {
    const changed = lastAction.current !== action;
    lastAction.current = action;
    setUntil((cur) => (changed || !bounds || !cur || cur < bounds.min || cur > bounds.max ? (bounds ? bounds.value : "") : cur));
  }, [action, boundsKey]);
  const resolutions = (policy && policy.resolutions && policy.resolutions[kind]) || [];

  // The queue as the page shows it: the rows with the decisions still in flight, filtered, sorted and grouped.
  const view = useMemo(() => rows.map((row) => {
    const mine = optimistic.get(row.alert_id) || overrides.get(row.alert_id);
    const base = { ...row, effective_state: stateOf(row), entity: entityOf(row, kind), at: facets(row, kind).period };
    return mine ? { ...base, pending: true, action: mine.action, valid_until: mine.valid_until ?? row.valid_until } : base;
  }), [rows, optimistic, overrides, kind]);
  const choices = useMemo(() => options(view, kind), [view, kind]);
  const filtered = useMemo(() => applyFilters(view, filter, kind), [view, filter, kind]);
  const groups = useMemo(() => groupRows(sortRows(filtered, sort), groupBy, kind), [filtered, sort, groupBy, kind]);
  const visible = useMemo(() => visibleRows(groups, collapsed, groupBy), [groups, collapsed, groupBy]);

  // The decision is drawn only when an alert carries one: an empty column reads as a defect.
  const columns = COLUMNS.filter((c) => (c === "action" ? view.some((r) => r.action) : c !== "entity" || across));

  const has = (id) => view.some((r) => r.alert_id === id);
  const focus = has(cursor) ? cursor : has(openId) ? openId : "";
  const chosen = view.filter((r) => selected.has(r.alert_id));
  const panelRow = openId ? view.find((r) => r.alert_id === openId) : null;

  useEffect(() => {
    if (!cursor) return;
    const row = document.querySelector(`[data-test=alerts-table] tr[data-id="${CSS.escape(cursor)}"]`);
    if (row && row.scrollIntoView) row.scrollIntoView({ block: "nearest" });
  }, [cursor]);

  const select = (ids, on) => {
    const next = new Set(selected);
    ids.forEach((id) => (on ? next.add(id) : next.delete(id)));
    setSelected(next);
  };
  const pick = (id, on, shift) => {
    if (shift && anchor && anchor !== id) select(range(visible, anchor, id), true);
    else select([id], on);
    setAnchor(id);
    setCursor(id);
  };
  const open = (id) => { setOpenId(id); setCursor(id); };
  const move = (step) => {
    if (!visible.length) return;
    const at = visible.findIndex((r) => r.alert_id === focus);
    const next = at < 0 ? (step > 0 ? 0 : visible.length - 1) : Math.min(visible.length - 1, Math.max(0, at + step));
    setCursor(visible[next].alert_id);
    if (openId) setOpenId(visible[next].alert_id);
  };

  useShortcuts({
    j: () => move(1), k: () => move(-1),
    x: () => { if (focus) pick(focus, !selected.has(focus), false); },
    "/": () => { if (searchRef.current) searchRef.current.focus(); },
    "?": () => setHelp((on) => !on),
    Escape: () => { if (help) setHelp(false); else if (openId) setOpenId(""); },
    ...Object.fromEntries(Object.entries(KEY_ACTION).map(([key, kindOf]) => [key, () => {
      setAction(kindOf);
      if (reasonRef.current) reasonRef.current.focus();
    }])),
  });

  // --- writing -----------------------------------------------------------------------------------------------
  const settle = async (ids) => {
    await reloadDecisions();
    setOptimistic((old) => withKey(old, ids));
    setOverrides(new Map());
  };
  const report = (error, batch) => {
    const done = written.current.length;
    const newer = error.newer;
    const more = newer ? ` (now: ${words(newer.action)} by ${newer.author || "someone else"})` : "";
    const lead = done ? `${done} of ${done + batch.length} alerts written before the refusal. ` : "";
    onError([lead + error.message + more, toldOf([...replies.current, error.reply || {}])].filter(Boolean).join(" "));
  };
  const nameFor = (row) => name || (row ? entityOf(row, kind) : "");
  const sendOne = async (batch, body, single) => {
    setOptimistic((old) => withKey(old, batch, { action: body.action, valid_until: body.valid_until }));
    try {
      if (single) {
        const row = view.find((r) => r.alert_id === batch[0]);
        replies.current.push(await api("/api/" + kind + "/action", { ...body, alert_id: batch[0], name: nameFor(row), ...(row ? { seen: row.seen ?? "" } : {}) }));
      } else {
        const targets = batch.map((id) => { const row = view.find((r) => r.alert_id === id); return { name: nameFor(row), alert_id: id, seen: row?.seen ?? "" }; });
        replies.current.push(await api("/api/" + kind + "/actions", { decision: body, targets }));
      }
      written.current = [...written.current, ...batch];
      return true;
    } catch (error) {
      setOptimistic((old) => withKey(old, batch)); // the rows go back to what they were
      if (error.status === 409 && error.newer && error.newer.alert_id) {
        setOverrides((old) => withKey(old, [error.newer.alert_id], error.newer)); // the newer row replaces the guess
      }
      report(error, batch);
      if (error.status === 409 || written.current.length) {
        setSelected(new Set([...selected].filter((id) => !written.current.includes(id))));
        await settle(written.current);
      }
      return false;
    }
  };
  const finish = async (note = "") => {
    const ids = written.current;
    setSelected(new Set());
    setVersion((n) => n + 1);
    setAction("ignore");
    const text = [note, toldOf(replies.current)].filter(Boolean).join(" ");
    if (text) onError(text);
    await settle(ids);
  };

  const submit = async (event) => {
    event.preventDefault();
    if (busy || plan) return;
    const body = Object.fromEntries([...new FormData(event.currentTarget)].filter(([, v]) => v));
    if (body.action !== "ignore" && body.action !== "snooze") delete body.valid_until;
    if (body.action !== "closed") delete body.resolution;
    const ids = chosen.length ? chosen.map((r) => r.alert_id) : focus ? [focus] : [];
    if (!ids.length) { onError(NOTHING); return; }
    onError("");
    written.current = [];
    replies.current = [];
    const single = !chosen.length;
    const groupsOf = single ? [ids] : batches(ids, MAX_BULK);
    if (groupsOf.length > 1) { setPlan({ body, groups: groupsOf, at: 0 }); return; }
    setBusy(true);
    try {
      if (await sendOne(ids, body, single)) await finish();
    } finally { setBusy(false); }
  };
  const confirmBatch = async () => {
    if (!plan || busy) return;
    setBusy(true);
    try {
      const ok = await sendOne(plan.groups[plan.at], plan.body, false);
      if (!ok) setPlan(null);
      else if (plan.at + 1 < plan.groups.length) setPlan({ ...plan, at: plan.at + 1 });
      else { setPlan(null); await finish(); }
    } finally { setBusy(false); }
  };

  const cancel = async () => {
    setPlan(null);
    if (!written.current.length) return;
    await finish(`${written.current.length} alerts written; the rest was cancelled.`);
  };

  // --- markup ------------------------------------------------------------------------------------------------
  const flip = (column) => setSort((old) => ({ column, dir: old.column === column ? -old.dir : 1 }));
  const mark = (column) => (sort.column === column ? (sort.dir > 0 ? " ▲" : " ▼") : "");
  const toggleGroup = (key) => setCollapsed((old) => {
    const next = new Set(old);
    if (next.has(key)) next.delete(key); else next.add(key);
    return next;
  });
  const choose = (key, text) => (choices[key].length ? html`<label class="field"><span>${text}</span>
    <select value=${filter[key]} onChange=${(e) => setFilter({ ...filter, [key]: e.target.value })} data-test=${"filter-" + key}>
      <option value="">All</option>${choices[key].map((v) => html`<option value=${v}>${key === "severity" || key === "state" ? words(v) : v}</option>`)}
    </select></label>` : null);
  const headOf = (column) => (column === "entity" ? ENTITY[kind] : HEADS[column] || label(column));
  const cells = {
    entity: (r) => html`<td class="entity" title=${r.entity}>${r.entity}</td>`,
    severity: (r) => html`<td><${Badge} value=${r.severity || "open"} square=${true} /></td>`,
    alert_id: (r) => html`<td><span class="title" title=${exact(r.last_value ?? r.value)}>${titleOf(r, kind)}</span><span class="message">${r.message}</span></td>`,
    effective_state: (r) => html`<td class="quiet">${words(r.effective_state || "open")}${r.pending ? html` <${Badge} value="pending" />` : null}</td>`,
    action: (r) => html`<td class="quiet">${r.action ? words(r.action) : ""}${r.action && r.valid_until ? html`<br />until ${show("valid_until", r.valid_until)}` : null}</td>`,
    at: (r) => html`<td class="quiet">${r.at}</td>`,
  };

  const row = (r) => html`<tr key=${r.alert_id} data-id=${r.alert_id} class=${"pick" + (r.alert_id === focus ? " cursor" : "")
      + (r.alert_id === openId ? " open" : "") + (selected.has(r.alert_id) ? " checked" : "")} aria-current=${r.alert_id === focus ? "true" : null}
      onClick=${(e) => (e.shiftKey ? (e.preventDefault(), pick(r.alert_id, true, true)) : open(r.alert_id))}>
    <td><input type="checkbox" aria-label=${"Select " + r.alert_id} checked=${selected.has(r.alert_id)}
      onClick=${(e) => { e.stopPropagation(); pick(r.alert_id, e.target.checked, e.shiftKey); }} /></td>
    ${columns.map((column) => cells[column](r))}
  </tr>`;

  const body = !view.length ? html`<div class="empty" data-test="alerts-table">${ok(resource) ? "No open alert." : "The alerts could not be read."}</div>`
    : !filtered.length ? html`<div class="empty" data-test="alerts-table">No alert matches the filters.</div>`
    : html`<div class="table-wrap"><table data-test="alerts-table">
      <thead><tr><th><span class="sr-only">Selected</span></th>
        ${columns.map((column) => html`<th aria-sort=${sort.column === column ? (sort.dir > 0 ? "ascending" : "descending") : "none"}>
          <button type="button" onClick=${() => flip(column)}>${headOf(column)}${mark(column)}</button></th>`)}</tr></thead>
      <tbody>${groups.flatMap((g) => [
        groupBy ? html`<tr key=${"group:" + g.key} class="group" data-test="group-row"><td colspan=${columns.length + 1}>
          <button type="button" aria-expanded=${!collapsed.has(g.key)} onClick=${() => toggleGroup(g.key)}>
            <span>${collapsed.has(g.key) ? "▸" : "▾"} ${groupBy === "entity" ? ENTITY[kind] : label(groupBy)} · ${g.title}</span><span>${plural(g.rows.length, "alert")}</span>
          </button></td></tr>` : null,
        ...(groupBy && collapsed.has(g.key) ? [] : g.rows.map(row)),
      ])}</tbody>
    </table></div>`;

  const waiting = pending(resource);
  if (waiting) return html`<section class="card" data-test="alerts">${waiting}</section>`;
  return html`<div class="stack" data-test="alerts"><${Stale} resource=${resource} />
    <p class="shortcuts">Shortcuts <kbd>j</kbd><kbd>k</kbd> move <kbd>x</kbd> select <kbd>i</kbd> ignore <kbd>s</kbd> snooze <kbd>c</kbd> close <kbd>a</kbd> analysis
      <button type="button" class="btn link" onClick=${() => setHelp(true)} data-test="help-open">All shortcuts (?)</button></p>
    <div class="filter-card filters" data-test="filters">
      <label class="search-field"><${Icon} name="search" size=${14} /><input type="search" ref=${searchRef} placeholder="Search the messages ( / )" aria-label="Search the messages"
        value=${filter.search} data-test="search" onInput=${(e) => setFilter({ ...filter, search: e.target.value })} /></label>
      ${across ? choose("entity", ENTITY[kind]) : null}${choose("severity", "Severity")}${choose("state", "State")}${choose("column", "Column")}${choose("metric", "Metric")}
      ${choose("segment", "Segment")}
      <label class="field"><span>Pending</span>
        <select value=${filter.pending} onChange=${(e) => setFilter({ ...filter, pending: e.target.value })} data-test="filter-pending">
          <option value="">All</option><option value="yes">Pending</option><option value="no">Not pending</option></select></label>
      <label class="field"><span>Group by</span>
        <select value=${groupBy} onChange=${(e) => setGroupBy(e.target.value)} data-test="group-by">
          <option value="">None</option>${across ? html`<option value="entity">${ENTITY[kind]}</option>` : null}<option value="column">Column</option><option value="metric">Metric</option>
          <option value="segment">Segment</option></select></label>
      <button type="button" class="btn small" onClick=${() => { setFilter(NO_FILTER); setGroupBy(""); }}>Reset</button>
      <button type="button" class="btn small" disabled=${!filtered.length} data-test="select-all"
        onClick=${() => select(filtered.map((r) => r.alert_id), true)}>Select all ${filtered.length} matching</button>
    </div>
    <div class="split">
      <div class="split-main"><section class="card card-flush queue"><div class="strip"><span data-test="queue-count">${filtered.length} of ${view.length} alerts</span>
          <button type="button" class="btn link" disabled=${!selected.size} onClick=${() => setSelected(new Set())}>Clear selection</button></div>${body}
        <div class="card-foot"><${Badge} value="pending" /><span>A decision no run has folded yet. Each decision is a signed row.</span></div></section></div>
      ${panelRow ? panel({ row: panelRow, kind, theme, onClose: () => setOpenId(""), openSeries: () => openSeries(panelRow), openRuns: () => openRuns(panelRow) }) : null}
    </div>
    <form class="action-bar" key=${version} onSubmit=${submit} data-test="action-bar" aria-label="Decision"
      data-policy=${policy ? "ready" : policyError ? "error" : "loading"}>
      ${!policy && policyError ? html`<p class="banner" role="alert" data-test="policy-error">
        The acceptance policy could not be read: ${policyError}</p>` : null}
      <p class="target" data-test="selection">${chosen.length ? `${chosen.length} selected` : focus ? "Focused: " + focus : "No alert selected"}</p>
      <div class="choices" role="radiogroup" aria-label="Decision">${ACTIONS.map(([value, text]) => html`<label class="choice"><input type="radio" name="action" value=${value}
        checked=${action === value} onChange=${() => setAction(value)} />${text}</label>`)}</div>
      ${action === "closed" && resolutions.length ? html`<label class="field"><span>Resolution</span>
        <select name="resolution">${resolutions.map((v) => html`<option value=${v}>${words(v)}</option>`)}</select></label>` : null}
      <label class="field"><span>Until</span>
        <input name="valid_until" type="date" disabled=${!bounds} min=${bounds ? bounds.min : null}
          max=${bounds ? bounds.max : null} value=${until} onInput=${(e) => setUntil(e.target.value)} /></label>
      <label class="reason"><span class="sr-only">${label("reason")}</span>
        <input name="reason" ref=${reasonRef} placeholder="Reason (required)" required /></label>
      <button class="btn primary" disabled=${busy || Boolean(plan)}>Save decision</button>
      ${plan ? html`<div class="confirm" data-test="batch-confirm" role="group" aria-label="Confirm the next batch">
        <span>A decision takes at most ${MAX_BULK} alerts: batch ${plan.at + 1} of ${plan.groups.length}: ${plan.groups[plan.at].length} alerts.</span>
        <button type="button" class="btn primary" disabled=${busy} data-test="batch-yes" onClick=${confirmBatch}>
          Confirm batch ${plan.at + 1} of ${plan.groups.length}</button>
        <button type="button" class="btn link" onClick=${cancel}>Cancel</button>
      </div>` : null}
    </form>
    ${help ? html`<${Help} onClose=${() => setHelp(false)} />` : null}
  </div>`;
}
