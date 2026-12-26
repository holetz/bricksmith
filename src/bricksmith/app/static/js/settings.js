// The Settings tab: parameters kept as data — in effect, a guided form to change one with a readable preview drawn on the
// series chart, proposals waiting for approval as cards and the history as a timeline.
import { html, useState } from "./lib.js";
import { Block, SettingsCut, Stale, Table, ok, pending } from "./ui.js";
import { api } from "./api.js";
import { ago, label, show, words } from "./format.js";
import { AMONG_READ, Compare, Direction, EditorFields, valuesOf, bodyOf, fieldOf, fromJson, goneKeys, parseValue, writtenOver, KEYED, Side } from "./settings-form.js";
import { Preview } from "./settings-preview.js";

// `edits` are the fields the person changed, `written` what they changed in the JSON (kept while the id is typed), `raw`
// the text of the JSON once they typed in it (else it follows the fields) and `from` what the form had filled it with.
const FRESH = { kind: "", key: "", edits: {}, written: [], advanced: false, raw: null, from: null, reason: "", effective_from: "" };

function Card({ row, current, cut, mine, decide, error }) {
  const [reason, setReason] = useState("");
  const go = (decision) => (event) => { event.preventDefault(); decide(row, decision, reason); };
  return html`<article class="proposal" data-test="proposal-card" data-change=${row.change_id}>
    <header><${Direction} value=${row.direction} /><strong>${row.kind}${row.key ? " · " + row.key : ""}</strong></header>
    <p class="subtle">by ${row.author}${row.created_at ? " · " + ago(row.created_at) : ""}${row.effective_from ? " · takes effect on " + show("effective_from", row.effective_from) : ""}</p>
    <${Compare} kind=${row.kind} current=${current} proposed=${row.body} cut=${cut} />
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

// The history lists the newest changes only; what is in effect and what waits are read apart from it.
function HistoryCut({ cut }) {
  if (!cut) return null;
  const since = html`<time datetime=${cut.since} title=${cut.since}>${show("created_at", cut.since)}</time>`;
  return html`<p class="hint entries-note" data-test="history-cut">${cut.partial
    ? html`More changes were written on ${since} than are listed here: only a part of them is, and no older one.`
    : html`Only the changes written since ${since} are listed: there are older ones.`}</p>`;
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
  const base = writtenOver(current ? current.body : undefined, form.written);
  const values = { ...valuesOf(form.kind, base), ...form.edits };
  const built = () => bodyOf(form.kind, key, form.edits, base);
  const raw = form.raw ?? JSON.stringify(built(), null, 2);
  const proposed = () => (form.advanced ? parseValue(raw) : built());
  const gone = () => {
    try { return goneKeys(form.kind, proposed()); } catch { return []; } // half-typed JSON names no key yet
  };

  const change = (patch) => {
    let next = { ...form, ...patch };
    if ("raw" in patch && patch.raw !== null && form.raw === null) next.from = built();
    if (patch.advanced === false && form.raw !== null) next = { ...next, ...fromJson(form.kind, form), raw: null };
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
      parsed = proposed();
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
  // Each list says "among the changes that were read" only when its own read was cut.
  const cut = settings.effective_cut;
  return html`<div class="stack" data-test="settings"><${Stale} resource=${resource} /><${SettingsCut} cut=${settings.cut} />
    <p class="subtle">Limits, persistence, owners and notifications kept as data. Relaxing a value asks for an approver who is not its author;
      tightening one applies at once.</p>
    <div class="split"><div class="split-main">
      <${Block} title="Waiting for approval" flush=${true} actions=${settings.pending.length ? html`<span class="tag count">${settings.pending.length}</span>` : null}>
        ${settings.pending.length ? html`<div data-test="settings-pending">${settings.pending.map((row) => html`<${Card}
          key=${row.change_id} row=${row} current=${inEffect(row)} cut=${cut} mine=${mine.has(row.change_id)} decide=${decide} error=${cardErrors[row.change_id]} />`)}</div>`
          : html`<div class="empty" data-test="settings-pending">${ok(resource) ? `No proposal waits${settings.pending_cut ? AMONG_READ : ""}.` : "The proposals could not be read."}</div>`}</${Block}>
      <${Block} title="Change a parameter">
        <form class="form editor" onSubmit=${submit} data-test="settings-form">
          <${EditorFields} kinds=${settings.kinds} state=${form} change=${change} current=${current} cut=${cut} gone=${gone()} errors=${errors} values=${values} raw=${raw}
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
      <${HistoryCut} cut=${settings.history_cut} />
      ${settings.history.length ? html`<ol class="entries" data-test="settings-history">${settings.history.map((row) => html`<li>
        <div class="tags"><strong>${row.kind}${row.key ? " · " + row.key : ""}</strong><time class="subtle end" datetime=${row.created_at} title=${row.created_at}>${show("created_at", row.created_at)}</time></div>
        <code><${Side} kind=${row.kind} value=${row.body} against=${row.body} /></code>
        <span class="reason">${words(row.state)} by ${row.author}: ${row.reason}</span></li>`)}</ol>`
        : html`<div class="empty" data-test="settings-history">${ok(resource) ? "No change yet." : "The history could not be read."}</div>`}</${Block}></aside></div>
    <${Block} title="In effect" flush=${true}><${Table} columns=${["kind", "key", "body", "effective_from", "state", "author"]} rows=${settings.effective}
      cells=${{ kind: (r) => html`<strong>${r.kind}</strong>`, body: (r) => html`<code>${JSON.stringify(r.body)}</code>` }}
      testid="settings-effective" empty=${ok(resource) ? (cut ? `Nothing set${AMONG_READ}.` : "Nothing set: the defaults apply.") : "The values could not be read."} /></${Block}>
  </div>`;
}
