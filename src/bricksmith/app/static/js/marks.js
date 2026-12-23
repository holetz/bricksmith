// The Marks tab (stability): the marks in force, a form to mark or unmark a period, and the reprocess job.
import { html, useEffect, useRef } from "./lib.js";
import { Block, MarksCut, Table, ok, useSubmit } from "./ui.js";
import { api } from "./api.js";
import { label } from "./format.js";

const COLUMNS = ["period", "mark", "reason", "author", "valid_until"];
const MARKS = ["accepted", "excluded", "regime_change", "invalid"];

// `aim` names the form a header action asked for, so its first field takes the focus.
export function MarksTab({ name, resource, reload, onError, aim }) {
  const root = useRef(null);
  useEffect(() => {
    const field = aim && root.current && root.current.querySelector(`[data-test=${aim}-form] input`);
    if (field) field.focus();
  }, [aim]);
  const undo = (row) => {
    const form = root.current.querySelector("[data-test=mark-form]");
    form.elements.period.value = row.period;
    form.elements.mark.value = "unmark";
    form.elements.reason.focus();
  };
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
  return html`<div class="split" data-test="marks" ref=${root}><div class="split-main"><${Block} title="Period marks in force" flush=${true} resource=${resource}>
    ${resource.cut ? html`<div class="card-foot"><${MarksCut} cut=${resource.cut} /></div>` : null}
    <${Table} columns=${COLUMNS} rows=${marks} testid="marks-table" empty=${ok(resource) ? (resource.cut ? "No mark that was read is in force." : "No mark in force.") : "The marks could not be read."} heads=${{ period: "Period" }} cells=${{ period: (m) => html`<strong>${m.period}</strong>` }}
      trail=${(m) => html`<td>${m.segment || m.column || m.metric ? null : html`<button type="button" class="btn small quiet" onClick=${() => undo(m)}>Undo</button>`}</td>`} />
  </${Block}></div><aside class="split-side" aria-label="Mark or reprocess"><${Block} title="Mark a period">
    <form class="form" key=${markVersion} onSubmit=${markSubmit} data-test="mark-form">
      <label class="field wide"><span>Period</span><input name="period" placeholder="period" required /></label>
      <label class="field"><span>${label("mark")}</span><select name="mark">
        ${MARKS.map((v) => html`<option value=${v}>${v}</option>`)}<option value="unmark">unmark</option></select></label>
      <label class="field wide"><span>${label("reason")}</span><input name="reason" placeholder="reason" required /></label>
      <button class="btn primary">Save mark</button>
    </form>
  </${Block}><${Block} title="Reprocess">
    <form class="form" key=${redoVersion} onSubmit=${redoSubmit} data-test="reprocess-form">
      <label class="field wide"><span>Periods</span><input name="periods" placeholder="2026-01,2026-02..2026-03" required /></label>
      <button class="btn primary">Run job</button>
    </form>
  </${Block}></aside></div>`;
}
