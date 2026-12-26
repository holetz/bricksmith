// The Settings tab: parameters kept as data — in effect, a guided form to change one with a readable preview drawn on the
// series chart, proposals waiting for approval as cards and the history as a timeline.
import { html, useState } from "./lib.js";
import { Block, SettingsCut, Stale, Table, ok, pending } from "./ui.js";
import { api } from "./api.js";
import { ago, label, show, words } from "./format.js";
import { AMONG_READ, Body, Compare, Direction, EditorFields, valuesOf, bodyOf, fieldOf, KEYED } from "./settings-form.js";
import { Preview } from "./settings-preview.js";

const FRESH = { kind: "", key: "", edits: {}, advanced: false, raw: "", reason: "", effective_from: "" };

function Card({ row, current, cut, mine, decide, error }) {
  const [reason, setReason] = useState("");
  const go = (decision) => (event) => { event.preventDefault(); decide(row, decision, reason); };
  return html`<article class="proposal" data-test="proposal-card" data-change=${row.change_id}>
    <header><${Direction} value=${row.direction} /><strong>${row.kind}${row.key ? " · " + row.key : ""}</strong></header>
    <p class="subtle">by ${row.author}${row.created_at ? " · " + ago(row.created_at) : ""}${row.effective_from ? " · takes effect on " + show("effective_from", row.effective_from) : ""}</p>
    <${Compare} current=${current} proposed=${row.body} cut=${cut} />
    <p><strong>Reason:</strong> ${row.reason}</p>
    ${mine ? html`<p class="hint" data-test="own-proposal">You proposed this: another approver must decide it.</p>` : null}
    <form class="form" onSubmit=${(e) => e.preventDefault()}>
      <label class="field wide"><span>Reason of the decision</span><input placeholder="reason" value=${reason}
        onInput=${(e) => setReason(e.target.value)} data-test="card-reason" /></label>
      <button type="button" class="btn primary" onClick=${go("approve")} data-test="card-approve">Approve</button>
      <button type="button" class="btn" onClick=${go("reject")} data-test="card-reject">Reject</button>
    </form>
    ${error ? html`<p class="field-error" role="alert" data-test="card-error">${error}</p>` : null}
  </article>`;
}

export function SettingsTab({ kind, name, resource, reload, onError, series, theme }) {
  const settings = resource.data;
  const [state, setState] = useState(FRESH);
  const [assessed, setAssessed] = useState(null);
  const [errors, setErrors] = useState({});
  const [saved, setSaved] = useState("");
  const [cardErrors, setCardErrors] = useState({});
  const [mine, setMine] = useState(() => new Set());
  const [seen, setSeen] = useState("");

  const form = settings ? { ...state, kind: state.kind || settings.kinds[0] } : state;
  const keyed = Boolean(KEYED[form.kind]);
  const key = keyed ? form.key.trim() : "";
  const current = settings ? settings.effective.find((r) => r.kind === form.kind && (r.key || "") === key) || null : null;
  const values = { ...valuesOf(form.kind, current && current.body), ...form.edits };
  const built = () => bodyOf(form.kind, key, values, current && current.body);

  const change = (patch) => {
    const next = { ...form, ...patch };
    if (patch.advanced === true) next.raw = JSON.stringify(built(), null, 2);
    if (patch.advanced === false) {
      try { next.edits = valuesOf(form.kind, JSON.parse(form.raw)); } catch { /* the raw text is not JSON: keep the fields */ }
    }
    setState(next);
    setErrors({});
  };

  const decide = async (row, decision, reason) => {
    try {
      onError("");
      setCardErrors((old) => ({ ...old, [row.change_id]: "" }));
      await api("/api/settings/" + decision, { change_id: row.change_id, reason, decision });
    } catch (error) {
      setCardErrors((old) => ({ ...old, [row.change_id]: error.message }));
      if (error.status !== 409) return;
    }
    await reload();
  };

  const submit = async (event) => {
    event.preventDefault();
    const go = event.submitter ? event.submitter.value : "preview";
    let parsed;
    try {
      parsed = form.advanced ? JSON.parse(form.raw) : built();
    } catch {
      setErrors({ body: "the value is not valid JSON" });
      return;
    }
    const body = { monitor: kind, name, kind: form.kind, key, body: JSON.stringify(parsed), reason: form.reason };
    if (form.effective_from) body.effective_from = form.effective_from;
    try {
      onError("");
      setErrors({});
      if (go === "preview") {
        const reply = await api("/api/settings/preview", body);
        setSeen(reply.seen);
        setSaved("");
        setAssessed({ reply, kind: form.kind, key, body: parsed });
        return;
      }
      const done = await api("/api/settings/propose", { ...body, seen });
      setSaved("Saved " + done.change.change_id + " as " + done.change.state);
      setMine((old) => new Set(old).add(done.change.change_id));
      setAssessed(null);
      setSeen("");
      setState({ ...FRESH, kind: form.kind });
    } catch (error) {
      if (error.status === 409) setSaved("A newer change exists: preview again.");
      else if (error.status === 400) setErrors({ [fieldOf(form.kind, error.message)]: error.message });
      onError(error.message);
    }
    await reload();
  };

  if (!settings) return html`<section class="card" data-test="settings">${pending(resource)}</section>`;
  const inEffect = (row) => settings.effective.find((r) => r.kind === row.kind && (r.key || "") === (row.key || "")) || null;
  const held = settings.cut ? AMONG_READ : "";
  return html`<div class="stack" data-test="settings"><${Stale} resource=${resource} /><${SettingsCut} cut=${settings.cut} />
    <p class="subtle">Limits, persistence, owners and notifications kept as data. Relaxing a value asks for an approver who is not its author;
      tightening one applies at once.</p>
    <div class="split"><div class="split-main">
      <${Block} title="Waiting for approval" flush=${true} actions=${settings.pending.length ? html`<span class="tag count">${settings.pending.length}</span>` : null}>
        ${settings.pending.length ? html`<div data-test="settings-pending">${settings.pending.map((row) => html`<${Card}
          key=${row.change_id} row=${row} current=${inEffect(row)} cut=${settings.cut} mine=${mine.has(row.change_id)} decide=${decide} error=${cardErrors[row.change_id]} />`)}</div>`
          : html`<div class="empty" data-test="settings-pending">${ok(resource) ? `No proposal waits${held}.` : "The proposals could not be read."}</div>`}</${Block}>
      <${Block} title="Change a parameter">
        <form class="form editor" onSubmit=${submit} data-test="settings-form">
          <${EditorFields} kinds=${settings.kinds} state=${form} change=${change} current=${current} cut=${settings.cut} errors=${errors} values=${values}
            keys=${settings.effective.filter((r) => r.kind === form.kind && r.key).map((r) => r.key)} />
          <label class="field"><span>${label("effective_from")}</span><input name="effective_from" type="date" value=${form.effective_from}
            onInput=${(e) => change({ effective_from: e.target.value })} /></label>
          <label class="field wide"><span>${label("reason")}</span><input name="reason" placeholder="reason" value=${form.reason}
            onInput=${(e) => change({ reason: e.target.value })} required /></label>
          <button class="btn" name="go" value="preview">Preview</button>
          <button class="btn primary" name="go" value="propose">Propose</button>
        </form>
        ${saved ? html`<p class="hint" role="status" data-test="settings-saved">${saved}</p>` : null}
        ${assessed ? html`<${Preview} assessed=${assessed.reply} kind=${assessed.kind} setting=${assessed.key} body=${assessed.body}
          series=${series} theme=${theme} />` : null}</${Block}>
    </div><aside class="split-side" aria-label="History"><${Block} title="History of changes">
      ${settings.history.length ? html`<ol class="entries" data-test="settings-history">${settings.history.map((row) => html`<li>
        <div class="tags"><strong>${row.kind}${row.key ? " · " + row.key : ""}</strong><time class="subtle end" datetime=${row.created_at} title=${row.created_at}>${show("created_at", row.created_at)}</time></div>
        <code><${Body} value=${row.body} against=${row.body} /></code>
        <span class="reason">${words(row.state)} by ${row.author}: ${row.reason}</span></li>`)}</ol>`
        : html`<div class="empty" data-test="settings-history">${ok(resource) ? "No change yet." : "The history could not be read."}</div>`}</${Block}></aside></div>
    <${Block} title="In effect" flush=${true}><${Table} columns=${["kind", "key", "body", "effective_from", "state", "author"]} rows=${settings.effective}
      cells=${{ kind: (r) => html`<strong>${r.kind}</strong>`, body: (r) => html`<code>${JSON.stringify(r.body)}</code>` }}
      testid="settings-effective" empty=${ok(resource) ? (settings.cut ? `Nothing set${held}.` : "Nothing set: the defaults apply.") : "The values could not be read."} /></${Block}>
  </div>`;
}
