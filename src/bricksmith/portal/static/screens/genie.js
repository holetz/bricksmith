// The "genie" screen: Genie spaces, their recent conversations and messages, and triage of wrong or unanswered ones.
// Drill: spaces -> conversations -> messages. A triage picks one class of a closed set and a decision (fix captures a
// spec; backlog waits; discard closes). "Suggest class" asks the assistant for a proposal and never saves it.
import { html, useState, api, useResource, ResourceView } from "/static/js/kit.js";

const BASE = "/api/panels/genie";
const q = (params) => new URLSearchParams(params).toString();

function Crumbs({ space, conversation, goSpaces, goConversations }) {
  return html`<nav class="tabs" aria-label="Genie location" data-test="crumbs">
    <a href="#/genie" onClick=${(e) => { e.preventDefault(); goSpaces(); }} aria-current=${space ? undefined : "page"}>Spaces</a>
    ${space ? html`<a href="#/genie" onClick=${(e) => { e.preventDefault(); goConversations(); }}
      aria-current=${conversation ? undefined : "page"}>${space.title || space.id}</a>` : null}
    ${conversation ? html`<span aria-current="page">${conversation.title || conversation.id}</span>` : null}
  </nav>`;
}

function Spaces({ tick, open }) {
  const data = useResource(`${BASE}/spaces`, tick);
  return html`<${ResourceView} resource=${data} isEmpty=${(d) => d.spaces.length === 0} empty="No Genie spaces in this workspace.">${(d) => html`
    <ul class="list" data-test="spaces">${d.spaces.map((s) => html`<li data-test="space" data-id=${s.id}>
      <button type="button" class="btn" onClick=${() => open(s)}>${s.title || s.id}</button>
      <div class="muted">${s.description || "No description."}</div>
      ${s.sources.length ? html`<div>Sources: ${s.sources.map((t) => html`<code class="chip">${t}</code> `)}</div>` : null}
    </li>`)}</ul>`}<//>`;
}

function Conversations({ tick, space, open }) {
  const data = useResource(`${BASE}/conversations?${q({ space: space.id })}`, tick);
  return html`<${ResourceView} resource=${data} isEmpty=${(d) => d.conversations.length === 0} empty="No conversations in this space.">${(d) => html`
    <ul class="list" data-test="conversations">${d.conversations.map((c) => html`<li data-test="conversation" data-id=${c.id}>
      <button type="button" class="btn" onClick=${() => open(c)}>${c.title || c.id}</button>
      <span class="muted"> ${c.created}</span></li>`)}</ul>`}<//>`;
}

function TriageForm({ space, conversation, message, classes, onDone }) {
  const current = message.triage || {};
  const [cls, setCls] = useState(current.class || "");
  const [decision, setDecision] = useState(current.decision || "backlog");
  const [note, setNote] = useState(current.note || "");
  const [sql, setSql] = useState(current.sql || "");
  const [instruction, setInstruction] = useState(current.instruction || "");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const run = async (fn) => {
    setBusy(true);
    try { await fn(); } catch (e) { setNotice({ error: true, text: e.message }); }
    setBusy(false);
  };
  const suggest = () => run(async () => {
    const done = await api(`${BASE}/suggest`, { method: "POST", body: {
      question: message.question, answer: message.answer, sql: message.sql, error: message.error } });
    if (done.class) { setCls(done.class); setNotice({ text: `Suggested: ${done.class}. Review before saving.` }); }
    else setNotice({ text: "The assistant proposed no class." });
  });
  const save = (event) => {
    event.preventDefault();
    return run(async () => {
      const done = await api(`${BASE}/triage`, { method: "POST", body: {
        space: space.id, conversation: conversation.id, message: message.id, class: cls, decision, note,
        question: message.question, sql, instruction } });
      setNotice({ text: done.row.spec ? `Saved; spec #${done.row.spec} captured.` : "Saved." });
      onDone();
    });
  };
  return html`<form class="capture-form" onSubmit=${save} data-test="triage-form">
    <label>Class <select value=${cls} required data-test="triage-class" onChange=${(e) => setCls(e.target.value)}>
      <option value="">Choose…</option>
      ${Object.entries(classes).map(([name, text]) => html`<option value=${name}>${name} — ${text}</option>`)}</select></label>
    <label>Decision <select value=${decision} data-test="triage-decision" onChange=${(e) => setDecision(e.target.value)}>
      ${["fix", "backlog", "discard"].map((d) => html`<option value=${d}>${d}</option>`)}</select></label>
    <label>Note <textarea rows="2" value=${note} data-test="triage-note" onInput=${(e) => setNote(e.target.value)} /></label>
    <label>Corrected SQL <textarea rows="3" value=${sql} data-test="triage-sql" onInput=${(e) => setSql(e.target.value)} /></label>
    <label>Instruction line <input value=${instruction} data-test="triage-instruction" onInput=${(e) => setInstruction(e.target.value)} /></label>
    <button type="submit" class="btn" disabled=${busy || !cls} data-test="triage-save">Save triage</button>
    <button type="button" class="btn" disabled=${busy} data-test="triage-suggest" onClick=${suggest}>Suggest class</button>
    ${notice ? html`<p role=${notice.error ? "alert" : "status"} data-test="triage-notice">${notice.text}</p>` : null}
  </form>`;
}

function Messages({ tick, space, conversation }) {
  const data = useResource(`${BASE}/messages?${q({ space: space.id, conversation: conversation.id })}`, tick);
  const known = useResource(`${BASE}/classes`);
  return html`<${ResourceView} resource=${data} isEmpty=${(d) => d.messages.length === 0} empty="No messages in this conversation.">${(d) => html`
    <ul class="list" data-test="messages">${d.messages.map((m) => html`<li data-test="message" data-id=${m.id}
        data-needs=${m.needs_triage ? "yes" : "no"}>
      <p><strong>${m.question}</strong></p>
      <p class="muted">${m.answer || "No answer."}</p>
      ${m.sql ? html`<pre><code>${m.sql}</code></pre>` : null}
      <p>
        ${m.failed ? html`<span class="chip marker-blocked" data-test="failed">■ failed${m.error ? `: ${m.error}` : ""}</span> ` : null}
        ${m.rating === "negative" ? html`<span class="chip" data-test="rating">👎 negative feedback</span> ` : null}
        ${m.rating === "positive" ? html`<span class="chip" data-test="rating">👍 positive feedback</span> ` : null}
        ${m.triage ? html`<span class="chip" data-test="triaged">triaged: ${m.triage.class} → ${m.triage.decision}${m.triage.spec ? ` (spec #${m.triage.spec})` : ""}</span>` : null}
      </p>
      ${known.data ? html`<details open=${m.needs_triage}><summary>Triage</summary>
        <${TriageForm} space=${space} conversation=${conversation} message=${m} classes=${known.data.classes}
          onDone=${data.reload} /></details>` : null}
    </li>`)}</ul>`}<//>`;
}

export default function Genie({ tick }) {
  const [space, setSpace] = useState(null);
  const [conversation, setConversation] = useState(null);
  return html`<section class="card" data-test="genie">
    <${Crumbs} space=${space} conversation=${conversation}
      goSpaces=${() => { setSpace(null); setConversation(null); }} goConversations=${() => setConversation(null)} />
    ${!space ? html`<${Spaces} tick=${tick} open=${setSpace} />`
      : !conversation ? html`<${Conversations} tick=${tick} space=${space} open=${setConversation} />`
      : html`<${Messages} tick=${tick} space=${space} conversation=${conversation} />`}
  </section>`;
}
