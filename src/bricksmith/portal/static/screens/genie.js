// The "genie" screen: the workspace's Genie spaces (table and detail), and the conversations of one chosen space as a
// table of messages with the triage form in the side detail. A triage picks one class of a closed set and a decision
// (fix captures a spec; backlog waits; discard closes). "Suggest class" asks the assistant and never saves.
// The server reads conversations per space, so the second view composes them for the chosen space only.
import {
  html, useState, useEffect, useRef, api, useResource, ResourceView, PageHead, Card, Split, Table, Chips, Facts,
  CodeBlock, KpiRow, Kpi, Tag, Loading, ErrorState, Empty, StateView, Behind, atLeast, plural, press, pressOf, stylesheet,
} from "/static/js/kit.js";

await stylesheet("/static/screens/genie.css");

export const ownsHead = true;

const BASE = "/api/panels/genie";
const AT_ONCE = 4;
const q = (params) => new URLSearchParams(params).toString();

// The API gives a time as epoch milliseconds or as ISO text; anything else is shown as it came.
function when(value) {
  if (!value) return "—";
  const date = new Date(/^\d{12,}$/.test(value) ? Number(value) : value);
  return Number.isNaN(date.getTime()) || !/^\d{4}|^\d{12,}$/.test(value) ? value : date.toISOString().replace("T", " ").slice(0, 16) + " UTC";
}

// The latest triage of each message, from the log (newest first).
function latestOf(rows) {
  const latest = new Map();
  for (const row of rows) {
    const key = `${row.space}\n${row.message}`;
    if (!latest.has(key)) latest.set(key, row);
  }
  return [...latest.values()];
}

// ---- spaces ----------------------------------------------------------------------------------------------------

// `floor`: lines of the triage log could not be read, so what it counts is a floor, and a floor of none is a dash.
function Spaces({ spaces, more, triaged, floor, pick }) {
  const figure = (n) => atLeast(n, floor) ?? "—";
  const [picked, setPicked] = useState("");
  const space = spaces.find((s) => s.id === picked) || spaces[0];
  const of = (id) => triaged.filter((r) => r.space === id);
  const backlog = (rows) => rows.filter((r) => r.decision === "backlog").length;
  const mine = of(space.id);
  // A space whose detail could not be read lists no source, the same as one with none: the total is then a floor.
  const sources = atLeast(new Set(spaces.flatMap((s) => s.sources)).size, more || spaces.some((s) => !s.sources.length));
  const columns = [
    { key: "title", label: "Space", className: "col-name", render: (s) => html`${s.title || s.id}<span class="sub"><code>${s.id}</code></span>` },
    { key: "sources", label: "Sources", className: "num", render: (s) => s.sources.length || "—" },
    { key: "triaged", label: "Triaged", className: "num", render: (s) => figure(of(s.id).length) },
    { key: "backlog", label: "In backlog", className: "num", render: (s) => figure(backlog(of(s.id))) },
  ];
  return html`<${KpiRow} data-test="figures">
      <${Kpi} label="Genie spaces" value=${atLeast(spaces.length, more)} />
      ${sources === null ? null : html`<${Kpi} label="Source tables of these spaces" value=${sources} />`}
      <${Kpi} label="Messages triaged" value=${figure(triaged.length)} />
      <${Kpi} label="Messages in the backlog" value=${figure(backlog(triaged))} tone=${backlog(triaged) ? "attention" : undefined} /><//>
    <${Split} label="Selected space" detail=${html`<${Card} data-test="detail" data-detail=${space.id}>
        <div class="detail-head"><span class="note">Genie space</span><h2>${space.title || space.id}</h2></div>
        <p>${space.description || "No description."}</p>
        <${Facts} tiles items=${[
          ["Sources", space.sources.length || "—"], ["Messages triaged", figure(mine.length)],
          ["In the backlog", figure(backlog(mine))], ["Captured as specs", figure(mine.filter((r) => r.spec).length)],
        ]} />
        <div><h3>Answers from</h3>${space.sources.length
          ? html`<ul class="sources">${space.sources.map((t) => html`<li key=${t}><code>${t}</code></li>`)}</ul>`
          : html`<p class="note">No source listed.</p>`}</div>
        <button type="button" class="btn strong" data-test="open-conversations" onClick=${() => pick(space.id)}>Triage conversations</button><//>`}>
      <${Card} flush>
        <${Table} data-test="spaces" caption="Genie spaces" columns=${columns} rows=${spaces} rowKey=${(s) => s.id}
          selected=${space.id} onPick=${setPicked} rowProps=${(s) => ({ "data-test": "space", "data-id": s.id })}
          foot=${`Triaged and backlog count this portal's triage log, latest decision per message.${more ? " The workspace has more spaces than are listed here." : ""}`} />
      <//>
    <//>`;
}

// ---- conversations ---------------------------------------------------------------------------------------------

// The messages of the space's recent conversations: one conversations read, then one messages read each, a few at a
// time. A conversation that cannot be read is counted, never dropped in silence. Not repeated on the periodic refresh.
function useMessages(space) {
  const [state, setState] = useState({ data: null, error: null, loading: true });
  const [stale, setStale] = useState([]); // conversations triaged whose re-read failed: the list is behind the log
  const seq = useRef(0);
  const read = async (again) => {
    const mine = ++seq.current;
    setState({ data: null, error: null, loading: true });
    setStale([]);
    try {
      const { conversations, more } = await api(`${BASE}/conversations?${q({ space })}`, { again });
      const found = new Array(conversations.length);
      let next = 0;
      let failed = 0;
      let cut = false;
      let refusal = null;
      const work = async () => {
        while (next < conversations.length && mine === seq.current) {
          const at = next++;
          const conversation = conversations[at];
          try {
            const answer = await api(`${BASE}/messages?${q({ space, conversation: conversation.id })}`, { again });
            cut = cut || answer.more;
            found[at] = answer.messages.map((m) => ({ ...m, conversation, key: `${conversation.id}/${m.id}` }));
          } catch (error) {
            failed += 1;
            refusal = error;
            found[at] = [];
          }
        }
      };
      await Promise.all(Array.from({ length: AT_ONCE }, work));
      const data = { rows: found.flat(), conversations: conversations.length, failed, cut, more, refusal };
      if (mine === seq.current) setState({ data, error: null, loading: false });
    } catch (error) {
      if (mine === seq.current) setState({ data: null, error, loading: false });
    }
  };
  useEffect(() => { read(); return () => { seq.current += 1; }; }, [space]);
  // After a triage only its conversation is read again; a failed read keeps what is shown and says it is behind.
  const reload = async (conversation) => {
    const mine = seq.current;
    try {
      const { messages } = await api(`${BASE}/messages?${q({ space, conversation: conversation.id })}`);
      if (mine !== seq.current) return;
      const fresh = new Map(messages.map((m) => [m.id, m]));
      setState((old) => ({ ...old, data: { ...old.data, rows: old.data.rows.map((row) => (
        row.conversation.id === conversation.id && fresh.has(row.id) ? { ...row, ...fresh.get(row.id) } : row)) } }));
      setStale((old) => old.filter((c) => c.id !== conversation.id));
    } catch {
      if (mine === seq.current) setStale((old) => [...old.filter((c) => c.id !== conversation.id), conversation]);
    }
  };
  return { ...state, stale, reload, again: () => read(press()) };
}

// Failed wins over negative feedback, so each message waiting is counted once.
const kindOf = (m) => (m.failed ? "failed" : m.rating === "negative" ? "negative" : "");

const FILTERS = [
  ["waiting", "To triage", (m) => m.needs_triage],
  ["failed", "Failed", (m) => m.needs_triage && kindOf(m) === "failed"],
  ["negative", "Negative feedback", (m) => m.needs_triage && kindOf(m) === "negative"],
  ["triaged", "Triaged", (m) => Boolean(m.triage)],
  ["all", "All messages", () => true],
];

function Kind({ message }) {
  const kind = kindOf(message);
  if (kind === "failed") return html`<${Tag} tone="critical">Failed<//>`;
  if (kind === "negative") return html`<${Tag} tone="attention">Negative feedback<//>`;
  return message.rating === "positive" ? html`<${Tag} tone="ok">Positive feedback<//>` : html`<span class="note">none</span>`;
}

function TriageForm({ space, message, classes, off, onDone }) {
  // The words that stand for a hidden text are no text: the form starts empty, or saving would record them.
  const hidden = Boolean(message.triage && message.triage.hidden);
  const current = hidden ? { class: message.triage.class, decision: message.triage.decision } : message.triage || {};
  const [cls, setCls] = useState(current.class || "");
  const [decision, setDecision] = useState((off && current.decision === "fix" ? "" : current.decision) || "backlog");
  const [note, setNote] = useState(current.note || "");
  const [sql, setSql] = useState(current.sql || "");
  const [instruction, setInstruction] = useState(current.instruction || "");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  // One key for what the form holds: sent again it is written once, and a changed form is another triage.
  const [formKey, setFormKey] = useState(press);
  const edit = (set) => (value) => { set(value); setFormKey(press()); };
  const run = async (fn) => {
    setBusy(true);
    try { await fn(); } catch (e) { setNotice({ error: true, text: e.message }); }
    setBusy(false);
  };
  const suggest = () => run(async () => {
    const done = await api(`${BASE}/suggest`, { method: "POST", body: {
      question: message.question, answer: message.answer, sql: message.sql, error: message.error } });
    if (done.class) { if (done.class !== cls) edit(setCls)(done.class); setNotice({ text: `Suggested: ${done.class}. Review before saving.` }); }
    else setNotice({ text: "The assistant proposed no class." });
  });
  const save = (event) => {
    event.preventDefault();
    return run(async () => {
      const done = await api(`${BASE}/triage`, { method: "POST", body: {
        space, conversation: message.conversation.id, message: message.id, class: cls, decision, note,
        question: message.question, sql, instruction, form_key: formKey } });
      setNotice({ text: done.row.spec ? `Saved; spec #${done.row.spec} captured.` : "Saved." });
      onDone();
    });
  };
  return html`<form class="capture-form" onSubmit=${save} data-test="triage-form">
    <label>Class <select value=${cls} required data-test="triage-class" onChange=${(e) => edit(setCls)(e.target.value)}>
      <option value="">Choose…</option>
      ${Object.entries(classes).map(([name, text]) => html`<option value=${name} selected=${name === cls}>${name}: ${text}</option>`)}</select></label>
    <label>Decision <select value=${decision} data-test="triage-decision" onChange=${(e) => edit(setDecision)(e.target.value)}>
      ${[["fix", "fix: capture a spec"], ["backlog", "backlog: keep waiting"], ["discard", "discard: close it"]].filter(([d]) => !off || d !== "fix").map(([d, text]) => html`<option value=${d} selected=${d === decision}>${text}</option>`)}</select></label>
    ${off ? html`<p class="note" data-test="writes-off">${off[0].toUpperCase() + off.slice(1)}</p>` : null}
    <label>Note <textarea rows="2" value=${note} data-test="triage-note" onInput=${(e) => edit(setNote)(e.target.value)} /></label>
    <label>Corrected SQL <textarea rows="3" value=${sql} data-test="triage-sql" onInput=${(e) => edit(setSql)(e.target.value)} /></label>
    <label>Instruction line <input value=${instruction} data-test="triage-instruction" onInput=${(e) => edit(setInstruction)(e.target.value)} /></label>
    ${hidden ? html`<p class="note" data-test="hidden-form">Saving records a new triage under your name, which becomes the current one; that one stays in the log.</p>` : null}
    <div class="page-actions">
      <button type="submit" class="btn strong" disabled=${busy || !cls} data-test="triage-save">Save triage</button>
      <button type="button" class="btn" disabled=${busy} data-test="triage-suggest" onClick=${suggest}>Suggest class</button>
    </div>
    ${notice ? html`<p role=${notice.error ? "alert" : "status"} data-test="triage-notice">${notice.text}</p>` : null}
  </form>`;
}

function MessageDetail({ space, title, message, classes, off, readOnly, refused, retry, onDone }) {
  return html`<${Card} data-test="detail" data-detail=${message.id}>
    <div class="detail-head"><span class="note">${title} · ${when(message.created)}</span><h2>${message.question}</h2></div>
    <div><h3>What happened</h3>
      <p>${message.answer || "No answer."}</p>
      ${message.failed ? html`<p class="ink-critical" data-test="failed">Failed${message.error ? `: ${message.error}` : ""}</p>` : null}
      ${message.rating === "none" ? null : html`<p data-test="rating">${message.rating === "negative" ? "Negative" : "Positive"} feedback</p>`}
      ${message.triage ? html`<p data-test="triaged">Triaged: ${message.triage.class} → ${message.triage.decision}${message.triage.spec ? ` (spec #${message.triage.spec})` : ""}</p>` : null}
      ${message.triage && message.triage.hidden ? html`<p class="note" data-test="hidden-text">${message.triage.note}</p>` : null}</div>
    ${message.sql ? html`<${CodeBlock} text=${message.sql} />` : null}
    <div><h3>What to do with it</h3>
      ${readOnly ? html`<p class="note">This portal is read-only.</p>`
        : refused ? html`<${ErrorState} error=${refused} retry=${retry} />`
        : classes && readOnly === false ? html`<${TriageForm} key=${message.key} space=${space} message=${message} classes=${classes} off=${off} onDone=${onDone} />`
          : html`<p class="note">Reading the classes…</p>`}</div><//>`;
}

function Conversations({ space, title, known, floor, askClasses, saved }) {
  const data = useMessages(space);
  const portal = useResource("/api/panels", 0);
  const [filter, setFilter] = useState("waiting");
  const [picked, setPicked] = useState("");
  if (data.loading) return html`<${Loading} />`;
  const again = () => { askClasses(); data.again(); };
  if (!data.data) return html`<${ErrorState} error=${data.error} retry=${again} />`;
  const { rows: all, conversations, failed, cut, more, refusal } = data.data;
  if (!conversations) return html`<${Empty} text=${more ? "No conversation on the first page; the space has more." : "No conversations in this space."} />`;
  if (failed === conversations) {
    return html`<${StateView} tone="error" role="alert" data-test="unread" kicker="Not read"
      title=${`None of the ${plural(conversations, "conversation")} could be read`} text=${refusal.message}
      actions=${html`<button type="button" class="btn" onClick=${again}>Read again</button>`} />`;
  }
  const partial = failed > 0 || cut || more;
  // A count of zero over part of the messages says nothing, so it is left out.
  // Lines of the log that were not read can only hide a triage, so the triaged count is then a floor too.
  const count = (keep, id) => atLeast(all.filter(keep).length, partial || (floor && id === "triaged")) ?? undefined;
  const unread = [
    failed ? `${plural(failed, "conversation")} could not be read.` : "",
    cut ? "Some conversations hold more messages than were read." : "",
    more ? "The space has more conversations." : "",
  ].filter(Boolean).join(" ");
  // What a refused read leaves the form waiting for; asking again reads both.
  const refused = known.error || portal.error;
  const retry = () => { known.reload(); portal.reload(); };
  const rows = all.filter(FILTERS.find(([id]) => id === filter)[2]);
  // The chosen message stays on screen after its triage takes it out of the filter.
  const message = all.find((m) => m.key === picked) || rows[0];
  const columns = [
    { key: "question", label: "Question", className: "col-name", render: (m) => html`${m.question}<span class="sub">${m.conversation.title || m.conversation.id}</span>` },
    { key: "when", label: "When", render: (m) => when(m.created).replace(" UTC", "") },
    { key: "kind", label: "Kind", render: (m) => html`<${Kind} message=${m} />` },
  ];
  return html`
    <${Chips} label="Filter messages" data-test="filter" value=${filter} onPick=${(id) => { setFilter(id); setPicked(""); }}
      options=${FILTERS.map(([id, text, keep]) => [id, text, count(keep, id)])} />
    ${data.stale.length ? html`<div class="notice" role="alert" data-test="stale">
      <span>The triage was saved, but the list could not be read again: what it shows is out of date.</span>
      <button type="button" class="btn btn-small" data-test="stale-retry" onClick=${() => { askClasses(); data.stale.forEach(data.reload); }}>Read again</button></div>` : null}
    ${failed ? html`<div class="notice" data-test="partial"><span>${plural(failed, "conversation")} could not be read; the counts are partial.</span>
      <button type="button" class="btn btn-small" onClick=${again}>Read again</button></div>` : null}
    <${Split} label="Selected message" detail=${message ? html`<${MessageDetail} space=${space} title=${title} message=${message}
        classes=${known.data && known.data.classes} off=${known.data && known.data.writes_off} readOnly=${portal.data ? Boolean(portal.data.read_only) : null} refused=${refused} retry=${retry} onDone=${() => { setPicked(message.key); data.reload(message.conversation); saved(); }} />` : null}>
      <${Card} flush>
        <${Table} data-test="messages" caption="Messages" columns=${columns} rows=${rows} rowKey=${(m) => m.key}
          selected=${message && message.key} onPick=${setPicked} empty=${partial || floor ? "No message read matches this filter." : "No message matches this filter."}
          rowProps=${(m) => ({ "data-test": "message", "data-id": m.id, "data-needs": m.needs_triage ? "yes" : "no" })}
          foot=${`Messages of ${plural(conversations - failed, "recent conversation")} of this space; times in UTC.${unread ? ` ${unread}` : ""}`} />
      <//>
    <//>`;
}

// ---- screen ----------------------------------------------------------------------------------------------------

export default function Genie({ panel, view, tick }) {
  const triage = view === "conversations";
  const spaces = useResource(`${BASE}/spaces`, tick);
  const log = useResource(`${BASE}/triage`, tick);
  const [chosen, setChosen] = useState("");
  const known = useResource(triage ? `${BASE}/classes` : null, 0); // the spaces view has no form to fill
  // What becomes of a message is said only once the classes were read, and a spec only where "fix" is a decision.
  const fate = known.data ? ` Each is ${known.data.decisions.includes("fix") ? "captured as a spec, " : ""}kept in the backlog or discarded.` : "";
  const list = spaces.data ? spaces.data.spaces : [];
  const space = list.find((s) => s.id === chosen) || list[0];
  // Classes whose last read failed are read again on a change of space and on a person's "Read again".
  const askClasses = () => { if (known.error) known.reload(); };
  useEffect(askClasses, [space && space.id]);
  useEffect(() => { if (pressOf(tick)) askClasses(); }, [tick]);
  const unread = (log.data && log.data.unread) || 0;
  const behind = [spaces, log].map((r) => ({ ...r, again: () => { askClasses(); r.again(); } }));
  const open = (id) => { setChosen(id); location.hash = "#/genie/conversations"; };
  return html`<div class="genie stack" data-test="genie">
    <${PageHead} panel=${panel} view=${view} lead=${triage
      ? `Questions Genie failed to answer or that got negative feedback, one space at a time.${fate}${spaces.data && spaces.data.more ? " The workspace has more spaces than the list offers." : ""}`
      : "The Genie spaces of the workspace, what each answers from and how far its triage has gone."}
      actions=${triage
        ? space ? html`<label class="field">Space <select data-test="space-select" onChange=${(e) => setChosen(e.target.value)}>
            ${list.map((s) => html`<option value=${s.id} selected=${s.id === space.id}>${s.title || s.id}</option>`)}</select></label>` : null
        : null} />
    <${Behind} resources=${behind} />
    ${unread ? html`<div class="notice" role="status" data-test="log-unread"><span>${plural(unread, "line")} of the triage log
      (${log.data.log}) could not be read. A count of its triages is a floor, and a message may have a triage on a line that
      was not read. The file is left as it is.</span></div>` : null}
    <${ResourceView} resource=${spaces} isEmpty=${(d) => d.spaces.length === 0}
      empty=${spaces.data && spaces.data.more ? "No space on the first page; the workspace has more." : "No Genie spaces in this workspace."}>${() => (triage
      ? html`<${Conversations} key=${space.id} space=${space.id} title=${space.title || space.id} known=${known} floor=${unread > 0} askClasses=${askClasses} saved=${log.reload} />`
      : html`<${ResourceView} resource=${log}>${(d) => html`<${Spaces} spaces=${list} more=${spaces.data.more} triaged=${latestOf(d.rows)} floor=${unread > 0} pick=${open} />`}<//>`)}<//>
  </div>`;
}
