// The Alerts tab: the queue with a checkbox per alert for bulk decisions, a pending badge until a run folds the
// decision, and the decision form bounded by the project's acceptance window.
import { html, useState, useEffect } from "./lib.js";
import { Block, Table, Badge, useSubmit } from "./ui.js";
import { api, addDays } from "./api.js";
import { label } from "./format.js";

const COLUMNS = ["alert_id", "severity", "effective_state", "state", "action", "valid_until", "message"];
const ACTIONS = [["ignore", "Ignore"], ["snooze", "Snooze"], ["closed", "Close"], ["analysis", "Analysis"]];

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

export function AlertsTab({ kind, name, resource, policy, selected, setSelected, reload, onError, rows }) {
  const [action, setAction] = useState("ignore");
  const [until, setUntil] = useState("");
  const [alertId, setAlertId] = useState("");
  const bounds = acceptanceWindow(policy, action);
  useEffect(() => { setUntil(bounds ? bounds.value : ""); }, [action, policy]);
  const resolutions = (policy && policy.resolutions && policy.resolutions[kind]) || [];
  const seenOf = (id) => rows.find((r) => r.alert_id === id)?.seen;

  const send = (body) => {
    if (body.action !== "ignore" && body.action !== "snooze") delete body.valid_until;
    if (body.action !== "closed") delete body.resolution;
    if (selected.size) {
      delete body.alert_id;
      const targets = [...selected].map((id) => ({ name, alert_id: id, seen: seenOf(id) ?? "" }));
      return api("/api/" + kind + "/actions", { decision: body, targets }).then((reply) => {
        setSelected(new Set());
        return reply;
      });
    }
    if (!body.alert_id) throw new Error("pick an alert: type its id or tick it in the queue");
    const seen = seenOf(body.alert_id);
    return api("/api/" + kind + "/action", { ...body, name, ...(seen === undefined ? {} : { seen }) });
  };
  const [submit, version] = useSubmit({
    send, onError, after: async () => { setAlertId(""); setAction("ignore"); await reload(); },
  });

  const toggle = (id, on) => {
    const next = new Set(selected);
    if (on) next.add(id); else next.delete(id);
    setSelected(next);
  };
  const lead = (row) => html`<td><input type="checkbox" aria-label=${"Select " + row.alert_id} checked=${selected.has(row.alert_id)}
    onClick=${(e) => e.stopPropagation()} onChange=${(e) => toggle(row.alert_id, e.target.checked)} /></td>`;
  const trail = (row) => html`<td>${row.pending ? html`<${Badge} value="pending" />` : null}</td>`;

  return html`<${Block} title="Alert queue" resource=${resource} testid="alerts">
    <p class="hint">Tick alerts to decide on all of them at once; a decision no run has folded yet is marked
      <${Badge} value="pending" />.</p>
    <${Table} columns=${COLUMNS} rows=${rows} lead=${lead} trail=${trail} onPick=${(row) => setAlertId(row.alert_id)}
      testid="alerts-table" empty="No open alert." />
    <form class="form" key=${version} onSubmit=${submit} data-test="decision-form">
      <label class="field wide"><span>${label("alert_id")}</span>
        <input name="alert_id" placeholder="alert id (or tick alerts)" value=${alertId} onInput=${(e) => setAlertId(e.target.value)} /></label>
      <label class="field"><span>${label("action")}</span>
        <select name="action" value=${action} onChange=${(e) => setAction(e.target.value)}>
          ${ACTIONS.map(([value, text]) => html`<option value=${value}>${text}</option>`)}
        </select></label>
      ${action === "closed" && resolutions.length ? html`<label class="field"><span>Resolution</span>
        <select name="resolution">${resolutions.map((v) => html`<option value=${v}>${v}</option>`)}</select></label>` : null}
      <label class="field"><span>${label("valid_until")}</span>
        <input name="valid_until" type="date" disabled=${!bounds} min=${bounds ? bounds.min : null}
          max=${bounds ? bounds.max : null} value=${until} onInput=${(e) => setUntil(e.target.value)} /></label>
      <label class="field wide"><span>${label("reason")}</span><input name="reason" placeholder="reason" required /></label>
      <button class="btn primary">Save decision</button>
    </form>
  </${Block}>`;
}
