// The Settings tab: parameters kept as data — in effect, waiting for approval, a form to change one and the history.
import { html, useState, useRef } from "./lib.js";
import { Block, Table, useSubmit } from "./ui.js";
import { api } from "./api.js";
import { label } from "./format.js";

const shown = (row) => ({ ...row, body: JSON.stringify(row.body) });

// What a change would do: the value in effect, the direction, the diff and the alerts it opens or closes.
function describe(assessed) {
  const lines = ["direction: " + assessed.direction + (assessed.direction === "relax" ? " (needs an approver)" : "")];
  if (assessed.current) lines.push("in effect: " + JSON.stringify(assessed.current.body));
  assessed.diff.forEach((d) => lines.push(JSON.stringify(d)));
  const preview = assessed.preview;
  if (!preview.supported) lines.push(preview.note);
  else lines.push("colors changed: " + preview.changes.length + ", alerts opened: " + preview.opened.length
    + ", closed: " + preview.closed.length);
  return lines.join("\n");
}

export function SettingsTab({ kind, name, resource, reload, onError }) {
  const settings = resource.data;
  const [preview, setPreview] = useState("");
  const [changeId, setChangeId] = useState("");
  const seen = useRef("");

  const [decide, decideVersion] = useSubmit({
    onError, after: reload, send: (body) => api("/api/settings/" + body.decision, body),
  });
  const change = async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const go = event.submitter ? event.submitter.value : "preview";
    const body = Object.fromEntries([...new FormData(form)].filter(([, v]) => v));
    body.monitor = kind;
    body.name = name;
    try {
      onError("");
      if (go === "preview") {
        const assessed = await api("/api/settings/preview", body);
        seen.current = assessed.seen;
        setPreview(describe(assessed));
        return;
      }
      const done = await api("/api/settings/propose", { ...body, seen: seen.current });
      setPreview("saved " + done.change.change_id + " as " + done.change.state);
      form.reset();
      seen.current = "";
    } catch (error) {
      if (error.status === 409) setPreview("a newer change exists: preview again");
      onError(error.message);
    }
    await reload();
  };

  return html`<${Block} title="Settings" resource=${resource} testid="settings">
    ${settings ? html`
    <p class="hint">Parameters kept as data. A change that tightens the value in effect applies at once; one that relaxes
      it waits for an approver who is not its author.</p>
    <h4>In effect</h4>
    <${Table} columns=${["kind", "key", "body", "effective_from", "state", "author"]} rows=${settings.effective.map(shown)}
      testid="settings-effective" empty="Nothing set: the defaults apply." />
    <h4>Proposals waiting for approval</h4>
    <${Table} columns=${["change_id", "kind", "key", "body", "direction", "author", "reason"]}
      rows=${settings.pending.map(shown)} onPick=${(row) => setChangeId(row.change_id)} testid="settings-pending"
      empty="No proposal waits." />
    <form class="form" key=${decideVersion} onSubmit=${decide} data-test="settings-decide-form">
      <label class="field wide"><span>${label("change_id")}</span><input name="change_id" placeholder="change id (or pick a proposal)"
        value=${changeId} onInput=${(e) => setChangeId(e.target.value)} required /></label>
      <label class="field wide"><span>${label("reason")}</span><input name="reason" placeholder="reason" required /></label>
      <label class="field"><span>Decision</span><select name="decision"><option value="approve">approve</option>
        <option value="reject">reject</option></select></label>
      <button class="btn primary">Decide</button>
    </form>
    <h4>Change a parameter</h4>
    <form class="form" onSubmit=${change} data-test="settings-form">
      <label class="field"><span>${label("kind")}</span><select name="kind">
        ${settings.kinds.map((v) => html`<option value=${v}>${v}</option>`)}</select></label>
      <label class="field"><span>${label("key")}</span><input name="key" placeholder="key (rule id or metric)" /></label>
      <label class="field wide"><span>${label("body")}</span><textarea name="body" rows="4" placeholder="value as JSON" required></textarea></label>
      <label class="field"><span>${label("effective_from")}</span><input name="effective_from" type="date" /></label>
      <label class="field wide"><span>${label("reason")}</span><input name="reason" placeholder="reason" required /></label>
      <button class="btn" name="go" value="preview">Preview</button>
      <button class="btn primary" name="go" value="propose">Propose</button>
    </form>
    <pre class="preview" data-test="settings-preview">${preview}</pre>
    <h4>History</h4>
    <${Table} columns=${["created_at", "change_id", "state", "kind", "key", "body", "author", "reason"]}
      rows=${settings.history.map(shown)} testid="settings-history" empty="No change yet." />` : null}
  </${Block}>`;
}
