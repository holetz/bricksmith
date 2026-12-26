// One spec of the tasks screen, and the pieces its views share: the view links, the confirm dialog, the stage pill, the
// note form, the command line and the write helper. The epic and decide views live in epic.js and decide.js.
import {
  html, useRef, useState, api, useResource, ResourceView, Breadcrumb, Card, Split, Facts, Table, Tabs, Tag, CodeBlock, DecisionStrip,
  Dialog, Notice, Behind, plural, press,
} from "/static/js/kit.js";
import { Markdown, inline, safeHref } from "./markdown.js";

const BASE = "/api/panels/tasks";
export const read = (name, params = {}) => {
  const query = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== "" && v != null)).toString();
  return `${BASE}/${name}${query ? "?" + query : ""}`;
};
export const write = (name, body) => api(`${BASE}/${name}`, { method: "POST", body });
export const viewHref = (view) => "#/tasks" + (view ? "/" + encodeURIComponent(view) : "");
export const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);

export const ageWord = (days) => (days === 0 ? "today" : `${days} d`);
export const ageTitle = (days) => (days === 0 ? "created today" : `created ${plural(days, "day")} ago`);

// How far a spec got, from its own boxes: a bar beside "done/total". `stuck` paints it as blocked.
export function Progress({ done, total, stuck }) {
  if (!total) return html`<span class="progress note">no tasks</span>`;
  const word = `${done} of ${plural(total, "task")} done`;
  return html`<span class="progress" data-test="task-progress" title=${word}>
    <progress class=${stuck ? "stuck" : ""} max=${total} value=${done} aria-label=${word}></progress><span class="num">${done}/${total}</span></span>`;
}

// What stands on a screen when the tasks of some specs were not read: which of them are blocked is then not known.
export function TasksUnread({ missed, again }) {
  if (!missed) return null;
  return html`<div class="notice" role="status" data-test="tasks-unread">
    <span class="notice-text">The tasks of ${plural(missed.count, "spec")} could not be read. Which of them are blocked is not known. ${missed.reason}</span>
    <button type="button" class="btn btn-small" onClick=${again}>Read again</button></div>`;
}

const STAGES = ["captured", "proposed", "designed", "ready", "approved", "executing"];
const STAGE_TONE = { captured: "neutral", proposed: "neutral", designed: "neutral", archive: "ok", blocked: "critical" };
export function StageTag({ stage }) {
  const word = stage || "unknown";
  return html`<${Tag} tone=${STAGE_TONE[word] || "accent"} data-stage=${word}>${capital(word)}<//>`;
}

// A write whose answer was lost: nobody knows whether it was done.
export const isLost = (error) => Boolean(error) && (error.status === 504 || error.offline);

export function toNotice(error) {
  const conflict = error && error.status === 409;
  return { kind: "error", text: (error && error.message) || "The write failed.", lost: isLost(error), test: conflict ? "conflict" : "notice" };
}

// The notice of a write. "Not done" is only said of one that is known not to have been done.
export function WriteNotice({ notice, onClose }) {
  if (!notice || !notice.lost) return html`<${Notice} notice=${notice} onClose=${onClose} />`;
  return html`<div class="notice notice-error" role="alert" data-test="notice-lost"><strong>Not known</strong> ${notice.text}
    <button type="button" class="btn btn-small" onClick=${onClose} aria-label="Dismiss">×</button></div>`;
}

// `onConfirm` gets the key of this form, made as it opens: the server writes once for each key.
export function Confirm({ text, action, onConfirm, onClose }) {
  const [busy, setBusy] = useState(false);
  const [formKey] = useState(press);
  const go = async () => { setBusy(true); try { await onConfirm(formKey); } finally { setBusy(false); onClose(); } };
  return html`<${Dialog} title="Confirm" onClose=${onClose} test="confirm">
    <p>${text}</p>
    <div class="dialog-actions">
      <button type="button" class="btn" onClick=${onClose} data-test="confirm-no">Cancel</button>
      <button type="button" class="btn primary" onClick=${go} disabled=${busy} data-test="confirm-yes">${action}</button>
    </div><//>`;
}

// Asks, then stamps the approval of `spec` ({id, title, version}, the text the page showed as the button was pressed);
// `onDone` gets the notice either way.
export function ConfirmApproval({ spec, onDone, onClose }) {
  const approve = async (formKey) => {
    try {
      await write("approve", { spec: spec.id, version: spec.version, form_key: formKey });
      onDone({ kind: "ok", text: `#${spec.id} approved.` });
    } catch (error) {
      onDone(toNotice(error));
    }
  };
  return html`<${Confirm} text=${`Approve #${spec.id} "${spec.title}"? The store records your approval of the text you read.`} action="Approve"
    onClose=${onClose} onConfirm=${approve} />`;
}

export function NoteForm({ spec, onDone, field }) {
  const [text, setText] = useState("");
  const [formKey, setFormKey] = useState(press);
  const [busy, setBusy] = useState(false);
  const edit = (value) => { setText(value); setFormKey(press()); }; // another text is another note
  const save = async (event) => {
    event.preventDefault();
    setBusy(true);
    try {
      await write("note", { spec, text, form_key: formKey });
      edit("");
      onDone({ kind: "ok", text: `Note added to #${spec}.` });
    } catch (error) {
      onDone(toNotice(error));
    } finally {
      setBusy(false);
    }
  };
  return html`<form class="note-form" onSubmit=${save} data-test="note-form">
    <label>Note for #${spec}<textarea rows="3" value=${text} onInput=${(e) => edit(e.target.value)} ref=${field}
      data-test="note-text" required></textarea></label>
    <button type="submit" class="btn" disabled=${busy || !text.trim()} data-test="note-save">Add note</button></form>`;
}

// ---- one spec: header ------------------------------------------------------------------------------------------

// The derived stages as a track. A stage outside the usual six (a store may add one) closes the track as the current.
function StageTrack({ spec }) {
  const archived = spec.phase === "archive";
  const blocked = !archived && spec.blocked;
  const steps = archived || !spec.stage || spec.stage === "blocked" || STAGES.includes(spec.stage) ? STAGES : [...STAGES, spec.stage];
  const stuckAt = STAGES.includes(spec.stage) ? STAGES.indexOf(spec.stage) : STAGES.indexOf("executing");
  const now = archived ? steps.length : blocked ? stuckAt : steps.indexOf(spec.stage);
  const approved = spec.records.approved && spec.records.approved.date;
  const word = (step, i) => {
    if (i === now) return blocked ? "blocked" : "now";
    if (i > now) return "—";
    return step === "approved" && approved ? approved : "done";
  };
  return html`<ol class="stage-track" aria-label="Stage" data-test="stage-track">${steps.map((step, i) => html`<li
      class=${i < now ? "done" : i === now ? (blocked ? "stuck" : "now") : ""} aria-current=${i === now ? "step" : undefined}>
    <strong>${capital(step)}</strong><span>${word(step, i)}</span></li>`)}</ol>`;
}

function SpecHeader({ spec: s }) {
  const { links, epic, place } = s;
  const approval = s.records.approved || {};
  return html`<header class="card spec-card">
    <div class="spec-tags"><span class="tag tag-kind tag-dark">${s.is_epic ? "EPIC" : "TASK"}</span><code>${s.id}</code>
      <${StageTag} stage=${s.stage} />
      ${s.blocked && s.stage !== "blocked" ? html`<${Tag} tone="critical" data-test="blocked"
        title=${plural(s.blocked_tasks, "blocked task")}>Blocked<//>` : null}
      ${epic ? html`<a class="tag tone-neutral" href=${viewHref("epic:" + epic.id)}>Epic · ${epic.title || "#" + epic.id}</a>` : null}
      ${s.complexity ? html`<${Tag}>Complexity · ${s.complexity}<//>` : null}
      ${place ? html`<${Tag} data-test="place">Priority ${place.at} of ${place.of}<//>` : null}
      ${s.tags.map((t) => html`<${Tag}>${t}<//>`)}</div>
    <h1 data-test="spec-title">${s.title}</h1>
    <${Facts} inline items=${[
      ["Assignee", s.assignee || "nobody"],
      s.claimed && ["Agent", s.claimed, { "data-test": "claimed" }],
      links.branch && ["Branch", html`<code data-test="branch">${links.branch}</code>${links.base ? html`<span class="note"> from ${links.base}</span>` : null}`],
      links.pr && ["Pull request", html`<a href=${safeHref(links.pr)} target="_blank" rel="noopener noreferrer" data-test="pr-link">#${links.pr_number || "PR"}</a>`],
      s.approved && ["Approved", approval.by ? `by ${approval.by}` : "yes"],
      !s.ready && s.missing.length && ["Missing", s.missing.join(", ")],
    ]} />
    <${StageTrack} spec=${s} /></header>`;
}

// ---- one spec: tabs --------------------------------------------------------------------------------------------

const PREVIEW = 7; // the tasks the overview shows; the Tasks tab has them all

function Commit({ sha, page }) {
  const short = html`<code>${sha.slice(0, 7)}</code>`;
  return page ? html`<a class="task-commit" data-test="commit" href=${safeHref(page + sha)} target="_blank" rel="noopener noreferrer"
    aria-label=${`Commit ${sha.slice(0, 7)}`}>${short}</a>` : html`<span class="task-commit" data-test="commit">${short}</span>`;
}

function TaskRows({ tasks, page }) {
  return html`<ul class="task-rows">${tasks.map((t) => html`<li><${Tag} kind tone=${t.checked ? "ok" : t.blocked ? "critical" : "neutral"}>${
      t.checked ? "Done" : t.blocked ? "Blocked" : "To do"}<//>
    <span>${inline(t.text)}</span>${t.commit ? html`<${Commit} sha=${t.commit} page=${page} />` : null}</li>`)}</ul>`;
}

function CommitsUnread({ spec: s, again }) {
  if (!s.commits_unread) return null;
  return html`<${NotRead} what="The commits of these tasks" reason=${s.commits_unread} again=${again} />`;
}

const taskTitle = (s) => `Tasks (${s.tasks.filter((t) => t.checked).length}/${s.tasks.length})`;

// What stands where a text of the spec could not be read: never "not written", and a way to ask the store again.
export function NotRead({ what, reason, again }) {
  return html`<div class="notice notice-error" data-test="not-read"><span class="notice-text">${what} could not be read. ${reason}</span>
    <button type="button" class="btn btn-small" onClick=${again}>Read again</button></div>`;
}

function Section({ section, again }) {
  if (section.state === "unread") {
    return html`<${Card} class="card spec-section" data-heading=${section.heading}><h2>${section.heading}</h2>
      <${NotRead} what="This section" reason=${section.reason} again=${again} /><//>`;
  }
  return html`<${Card} class="card spec-section" data-heading=${section.heading}><h2>${section.heading}</h2><${Markdown} text=${section.body} level=${3} /><//>`;
}

function Overview({ spec: s, open, again }) {
  const written = s.sections.filter((x) => (x.heading === "Tasks" ? x.state === "unread" && !s.tasks.length : x.body || x.state === "unread"));
  const unwritten = s.sections.filter((x) => !x.body && x.state !== "unread" && !(x.heading === "Tasks" && s.tasks.length));
  const next = s.tasks.findIndex((t) => !t.checked);
  const from = Math.max(0, Math.min(next < 0 ? 0 : next - 1, s.tasks.length - PREVIEW));
  const [first, ...rest] = written;
  return html`${first ? html`<${Section} section=${first} again=${again} />` : null}
    ${s.tasks.length ? html`<${Card} title=${taskTitle(s)} actions=${s.tasks.length > PREVIEW ? html`<button type="button" class="btn btn-small"
      onClick=${() => open("tasks")}>See all</button>` : null}><${CommitsUnread} spec=${s} again=${again} />
      <${TaskRows} tasks=${s.tasks.slice(from, from + PREVIEW)} page=${s.commit_page} /><//>` : null}
    ${rest.map((x) => html`<${Section} section=${x} again=${again} key=${x.heading} />`)}
    ${unwritten.length ? html`<${Card} title="Still to write"><ul class="line-list">${unwritten.map((x) => html`<li data-heading=${x.heading}><strong>${x.heading}</strong> · ${
      x.state === "absent" ? "Not written yet." : "Empty."}</li>`)}</ul><//>` : null}`;
}

function TasksTab({ spec: s, again }) {
  const source = s.sections.find((x) => x.heading === "Tasks");
  if (source && source.state === "unread" && !s.tasks.length) return html`<${Section} section=${source} again=${again} />`;
  return html`<${Card} title=${taskTitle(s)} data-test="tasks-list"><${CommitsUnread} spec=${s} again=${again} />
      ${s.tasks.length ? html`<${TaskRows} tasks=${s.tasks} page=${s.commit_page} />` : html`<p class="muted">No tasks yet.</p>`}<//>
    ${source && source.state === "unread" ? html`<${NotRead} what="The text of this section" reason=${source.reason} again=${again} />` : null}
    ${source && source.body ? html`<details class="card"><summary>As the spec writes them</summary><${Markdown} text=${source.body} level=${3} /></details>` : null}`;
}

function Lines({ lines, empty }) {
  return lines.length ? html`<ul class="line-list">${lines.map((d) => html`<li>${inline(d)}</li>`)}</ul>` : html`<p class="muted">${empty}</p>`;
}

function DecisionsTab({ spec: s, again }) {
  const asked = s.sections.find((x) => x.heading === "Open Decisions" && (x.body || x.state === "unread"));
  return html`${s.discoveries_unread ? html`<${Card} title="Decisions and discoveries" data-test="decisions">
        <${NotRead} what="This section" reason=${s.discoveries_unread} again=${again} /><//>`
      : html`<${Card} title="Decisions" data-test="decisions"><${Lines} lines=${s.decisions} empty="None recorded." /><//>
        <${Card} title="Discoveries" data-test="discoveries"><${Lines} lines=${s.discoveries} empty="None." /><//>`}
    ${asked ? html`<${Section} section=${asked} again=${again} />` : null}`;
}

const plain = (value) => (value && typeof value === "object" ? JSON.stringify(value) : String(value));

function RecordsTab({ spec: s }) {
  const rows = Object.entries(s.records).filter(([, value]) => value != null);
  return html`<${Card} flush title="Records" note="what the store stamped on this spec"><${Table} rows=${rows} rowKey=${([name]) => name} empty="No record yet." columns=${[
      { key: "name", label: "Record", render: ([name]) => html`<strong>${name}</strong>` },
      { key: "value", label: "Value", render: ([, value]) => (typeof value === "object" && !Array.isArray(value)
        ? html`<${Facts} inline items=${Object.entries(value).map(([k, v]) => [k, plain(v)])} />` : plain(value)) }]} /><//>
    <details class="card"><summary>As JSON</summary><${CodeBlock} text=${JSON.stringify(s.records, null, 2)} data-test="records" /></details>`;
}

// ---- one spec: side column -------------------------------------------------------------------------------------

const LATEST = 5;

function Side({ spec: s, open, done, field, again }) {
  const source = s.sections.find((x) => x.heading === "Tasks");
  const unreadable = s.commits_unread || (!s.tasks.length && source && source.state === "unread");
  const commits = unreadable ? null : new Set(s.tasks.filter((t) => t.commit).map((t) => t.commit)).size;
  const without = s.tasks.filter((t) => t.checked && !t.commit).length;
  const commitsNote = unreadable ? "not read" : without ? `${plural(without, "done task")} without one` : "";
  const lines = [...s.discoveries.map((d) => ["Discovery", d]), ...s.decisions.map((d) => ["Decision", d])];
  return html`<${Card} title="Command line" actions=${s.claimed ? html`<${Tag} tone="accent">Agent active<//>` : null}>
      ${s.claimed ? html`<p class="note">claimed by ${s.claimed}</p>` : null}<${CodeBlock} text=${s.cli} data-test="view-cli" /><//>
    <${Card} title="Decisions and discoveries" actions=${lines.length > LATEST ? html`<button type="button" class="btn btn-small"
      onClick=${() => open("decisions")}>See all ${lines.length}</button>` : null}>
      ${lines.length ? html`<ul class="line-list">${lines.slice(0, LATEST).map(([kind, d]) => html`<li><strong>${kind}</strong> · ${inline(d)}</li>`)}</ul>`
        : s.discoveries_unread ? html`<${NotRead} what="They" reason=${s.discoveries_unread} again=${again} />`
          : html`<p class="muted">None recorded.</p>`}<//>
    <${Card} class="card spec-figures"><dl>
      <div><dt>Tasks done</dt><dd>${s.tasks.filter((t) => t.checked).length}/${s.tasks.length}</dd></div>
      <div><dt>Sections to write</dt><dd>${s.missing.length}</dd></div>
      <div><dt>Decisions</dt><dd>${s.discoveries_unread ? "—" : s.decisions.length}</dd></div>
      <div><dt>Discoveries</dt><dd>${s.discoveries_unread ? "—" : s.discoveries.length}</dd></div>
      <div data-test="commits-figure"><dt>Commits</dt><dd>${commits === null ? "—" : commits}</dd>
        ${commitsNote ? html`<dd class="note">${commitsNote}</dd>` : null}</div></dl><//>
    ${s.writable ? html`<${Card} title="Add a note"><${NoteForm} spec=${s.id} onDone=${done} field=${field} /><//>`
      : s.writes_off && !asksApproval(s) && !asksDecision(s) ? html`<p class="note" data-test="writes-off">${capital(s.writes_off)}</p>` : null}`;
}

// The two questions the strip above the tabs asks; where it asks one, it also says why the writes are off.
const asksApproval = (s) => s.phase === "plans" && s.ready && !s.approved;
const asksDecision = (s) => Boolean(s.waits && s.waits.kind === "decision");

function Decision({ spec: s, approve, note }) {
  const noteButton = s.writable ? html`<button type="button" class="btn" onClick=${note} data-test="strip-note">Add a note</button>` : null;
  if (asksApproval(s)) {
    const readWhole = Boolean(s.version); // a part that was not read cannot be approved
    const says = s.writes_off ? capital(s.writes_off) : s.approve_how ? s.approve_how
      : !s.can_approve ? "Someone with the approver role decides."
        : readWhole ? "The store records your approval of the text on this page."
          : "Part of it could not be read, so it cannot be approved here yet.";
    return html`<${DecisionStrip} data-test="decision-strip" title="Approve this spec and release it to build?"
      text=${`Every required section is written. ${says}`}
      actions=${html`${s.can_approve && readWhole ? html`<button type="button" class="btn primary" data-test="approve" onClick=${approve}>Approve</button>` : null}${noteButton}`} />
      ${s.approve_cli ? html`<${CodeBlock} text=${s.approve_cli} copy data-test="approve-cli" />` : null}`;
  }
  if (asksDecision(s)) {
    return html`<${DecisionStrip} data-test="decision-strip" title="How should this spec go on?"
      text=${[capital(s.waits.reason) + ".", s.writes_off && capital(s.writes_off)].filter(Boolean).join(" ")} actions=${noteButton} />`;
  }
  return null;
}

export function SpecView({ id, tick }) {
  const [notice, setNotice] = useState(null);
  const [asking, setAsking] = useState(null); // the spec as it was shown when Approve was pressed
  const [tab, setTab] = useState("overview");
  const field = useRef(null);
  const spec = useResource(read("spec", { id }), tick);
  const s = spec.data;
  // a refusal says the page is behind the store, so it is read past what is kept
  const done = (n) => { setNotice(n); if (n.kind === "error") spec.again(); else spec.reload(); };
  const crumbs = [{ text: "Tasks" }, { text: "Board", href: viewHref("") },
    ...(s && s.epic ? [{ text: s.epic.title || "#" + s.epic.id, href: viewHref("epic:" + s.epic.id) }] : []), { text: `Task ${id}` }];
  const Body = { overview: Overview, tasks: TasksTab, decisions: DecisionsTab, records: RecordsTab }[tab];
  return html`<${Breadcrumb} items=${crumbs} />
    <${WriteNotice} notice=${notice} onClose=${() => setNotice(null)} />
    <${Behind} resources=${[spec]} />
    <${ResourceView} resource=${spec}>${() => html`<div class="stack tasks-spec" data-test="spec-view">
      <${SpecHeader} spec=${s} />
      <${Decision} spec=${s} approve=${() => setAsking(s)} note=${() => field.current && field.current.focus()} />
      <${Tabs} label="Spec" current=${tab} onPick=${setTab} tabs=${[
        { id: "overview", text: "Overview" }, { id: "tasks", text: "Tasks", count: s.tasks.length },
        { id: "decisions", text: "Decisions", count: s.discoveries_unread ? undefined : s.decisions.length }, { id: "records", text: "Records" }]} />
      <${Split} label="About this spec" detail=${html`<${Side} spec=${s} open=${setTab} done=${done} field=${field} again=${spec.again} />`}>
        <div class="stack" role="tabpanel" aria-label=${capital(tab)}><${Body} spec=${s} open=${setTab} again=${spec.again} /></div><//>
      ${asking ? html`<${ConfirmApproval} spec=${asking} onDone=${done} onClose=${() => setAsking(null)} />` : null}</div>`}<//>`;
}
