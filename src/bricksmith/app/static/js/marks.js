// The Marks tab (stability): the marks in force, a form to mark or unmark a period, and the reprocess job.
import { html } from "./lib.js";
import { Block, Table, useSubmit } from "./ui.js";
import { api } from "./api.js";
import { label } from "./format.js";

const COLUMNS = ["period", "mark", "reason", "author", "valid_until"];
const MARKS = ["accepted", "excluded", "regime_change", "invalid"];

export function MarksTab({ name, resource, reload, onError }) {
  const marks = resource.data || [];
  const markSeen = (body) => {
    const held = marks.find((m) => m.period === body.period && !m.segment && !m.column && !m.metric);
    return held ? held.mark_id : "";
  };
  const [markSubmit, markVersion] = useSubmit({
    onError, after: reload,
    send: (body) => {
      const unmark = body.mark === "unmark";
      if (unmark) delete body.mark;
      const seen = markSeen(body);
      return api(unmark ? "/api/stability/unmark" : "/api/stability/mark", { ...body, name, seen });
    },
  });
  const [redoSubmit, redoVersion] = useSubmit({ onError, send: (body) => api("/api/stability/reprocess", body), after: reload });
  return html`<${Block} title="Marks in force" resource=${resource} testid="marks">
    <${Table} columns=${COLUMNS} rows=${marks} testid="marks-table" empty="No mark in force." />
    <form class="form" key=${markVersion} onSubmit=${markSubmit} data-test="mark-form">
      <label class="field"><span>${label("period")}</span><input name="period" placeholder="period" required /></label>
      <label class="field"><span>${label("mark")}</span><select name="mark">
        ${MARKS.map((v) => html`<option value=${v}>${v}</option>`)}<option value="unmark">unmark</option></select></label>
      <label class="field wide"><span>${label("reason")}</span><input name="reason" placeholder="reason" required /></label>
      <button class="btn primary">Save mark</button>
    </form>
    <h3>Reprocess</h3>
    <form class="form" key=${redoVersion} onSubmit=${redoSubmit} data-test="reprocess-form">
      <label class="field wide"><span>Periods</span><input name="periods" placeholder="2026-01,2026-02..2026-03" required /></label>
      <button class="btn primary">Run job</button>
    </form>
  </${Block}>`;
}
