// One spec of the tasks screen, and the pieces its views share: the view links, the confirm dialog, the stage pill, the
// note form, the command line and the write helper. The epic and decide views live in epic.js and decide.js.
import {
  html, useRef, useState, api, useResource, ResourceView, Breadcrumb, Card, Split, Facts, Table, Tabs, Tag, CodeBlock, DecisionStrip,
  Dialog, Notice,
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

const STAGES = ["captured", "proposed", "designed", "ready", "approved", "executing"];
const STAGE_TONE = { captured: "neutral", proposed: "neutral", designed: "neutral", archive: "ok", blocked: "critical" };
export function StageTag({ stage }) {
  const word = stage || "unknown";
  return html`<${Tag} tone=${STAGE_TONE[word] || "accent"} data-stage=${word}>${capital(word)}<//>`;
}

export function toNotice(error) {
  const conflict = error && error.status === 409;
  return { kind: "error", text: (error && error.message) || "The write failed.", test: conflict ? "conflict" : "notice" };
}

export function Confirm({ text, action, onConfirm, onClose }) {
  const [busy, setBusy] = useState(false);
  const go = async () => { setBusy(true); try { await onConfirm(); } finally { setBusy(false); onClose(); } };
  return html`<${Dialog} title="Confirm" onClose=${onClose} test="confirm">
    <p>${text}</p>
    <div class="dialog-actions">
      <button type="button" class="btn" onClick=${onClose} data-test="confirm-no">Cancel</button>
      <button type="button" class="btn primary" onClick=${go} disabled=${busy} data-test="confirm-yes">${action}</button>
    </div><//>`;
}

// Asks, then stamps the approval of `spec` ({id, title}); `onDone` gets the notice either way.
export function ConfirmApproval({ spec, onDone, onClose }) {
  const approve = async () => {
    try {
      await write("approve", { spec: spec.id });
      onDone({ kind: "ok", text: `#${spec.id} approved.` });
    } catch (error) {
      onDone(toNotice(error));
    }
  };
  return html`<${Confirm} text=${`Approve #${spec.id} "${spec.title}"? The store records your approval.`} action="Approve"
    onClose=${onClose} onConfirm=${approve} />`;
}

export function NoteForm({ spec, onDone, field }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const save = async (event) => {
    event.preventDefault();
    setBusy(true);
    try {
      await write("note", { spec, text });
      setText("");
      onDone({ kind: "ok", text: `Note added to #${spec}.` });
    } catch (error) {
      onDone(toNotice(error));
    } finally {
      setBusy(false);
    }
  };
  return html`<form class="note-form" onSubmit=${save} data-test="note-form">
    <label>Note for #${spec}<textarea rows="3" value=${text} onInput=${(e) => setText(e.target.value)} ref=${field}
      data-test="note-text" required></textarea></label>
    <button type="submit" class="btn" disabled=${busy || !text.trim()} data-test="note-save">Add note</button></form>`;
}

// ---- one spec: header ------------------------------------------------------------------------------------------

// The derived stages as a track. A stage outside the usual six (a store may add one) closes the track as the current.
function StageTrack({ spec }) {
  const archived = spec.phase === "archive";
  const blocked = spec.stage === "blocked";
  const steps = archived || blocked || !spec.stage || STAGES.includes(spec.stage) ? STAGES : [...STAGES, spec.stage];
  const now = archived ? steps.length : blocked ? steps.indexOf("executing") : steps.indexOf(spec.stage);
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

function TaskRows({ tasks }) {
  return html`<ul class="task-rows">${tasks.map((t) => html`<li><${Tag} kind tone=${t.checked ? "ok" : "neutral"}>${t.checked ? "Done" : "To do"}<//>
    <span>${inline(t.text)}</span></li>`)}</ul>`;
}

const taskTitle = (s) => `Tasks (${s.tasks.filter((t) => t.checked).length}/${s.tasks.length})`;

function Section({ section }) {
  return html`<${Card} class="card spec-section" data-heading=${section.heading}><h2>${section.heading}</h2><${Markdown} text=${section.body} level=${3} /><//>`;
}

function Overview({ spec: s, open }) {
  const written = s.sections.filter((x) => x.body && x.heading !== "Tasks");
  const unwritten = s.sections.filter((x) => !x.body && !(x.heading === "Tasks" && s.tasks.length));
  const next = s.tasks.findIndex((t) => !t.checked);
  const from = Math.max(0, Math.min(next < 0 ? 0 : next - 1, s.tasks.length - PREVIEW));
  const [first, ...rest] = written;
  return html`${first ? html`<${Section} section=${first} />` : null}
    ${s.tasks.length ? html`<${Card} title=${taskTitle(s)} actions=${s.tasks.length > PREVIEW ? html`<button type="button" class="btn btn-small"
      onClick=${() => open("tasks")}>See all</button>` : null}><${TaskRows} tasks=${s.tasks.slice(from, from + PREVIEW)} /><//>` : null}
    ${rest.map((x) => html`<${Section} section=${x} key=${x.heading} />`)}
    ${unwritten.length ? html`<${Card} title="Still to write"><ul class="line-list">${unwritten.map((x) => html`<li data-heading=${x.heading}><strong>${x.heading}</strong> · ${
      x.state === "absent" ? "Not written yet." : "Empty."}</li>`)}</ul><//>` : null}`;
}

function TasksTab({ spec: s }) {
  const source = s.sections.find((x) => x.heading === "Tasks");
  return html`<${Card} title=${taskTitle(s)} data-test="tasks-list">${s.tasks.length ? html`<${TaskRows} tasks=${s.tasks} />` : html`<p class="muted">No tasks yet.</p>`}<//>
    ${source && source.body ? html`<details class="card"><summary>As the spec writes them</summary><${Markdown} text=${source.body} level=${3} /></details>` : null}`;
}

function Lines({ lines, empty }) {
  return lines.length ? html`<ul class="line-list">${lines.map((d) => html`<li>${inline(d)}</li>`)}</ul>` : html`<p class="muted">${empty}</p>`;
}

function DecisionsTab({ spec: s }) {
  const asked = s.sections.find((x) => x.heading === "Open Decisions" && x.body);
  return html`<${Card} title="Decisions" data-test="decisions"><${Lines} lines=${s.decisions} empty="None recorded." /><//>
    <${Card} title="Discoveries" data-test="discoveries"><${Lines} lines=${s.discoveries} empty="None." /><//>
    ${asked ? html`<${Section} section=${asked} />` : null}`;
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

function Side({ spec: s, open, done, field }) {
  const lines = [...s.discoveries.map((d) => ["Discovery", d]), ...s.decisions.map((d) => ["Decision", d])];
  return html`<${Card} title="Command line" actions=${s.claimed ? html`<${Tag} tone="accent">Agent active<//>` : null}>
      ${s.claimed ? html`<p class="note">claimed by ${s.claimed}</p>` : null}<${CodeBlock} text=${s.cli} data-test="view-cli" /><//>
    <${Card} title="Decisions and discoveries" actions=${lines.length > LATEST ? html`<button type="button" class="btn btn-small"
      onClick=${() => open("decisions")}>See all ${lines.length}</button>` : null}>
      ${lines.length ? html`<ul class="line-list">${lines.slice(0, LATEST).map(([kind, d]) => html`<li><strong>${kind}</strong> · ${inline(d)}</li>`)}</ul>`
        : html`<p class="muted">None recorded.</p>`}<//>
    <${Card} class="card spec-figures"><dl>
      <div><dt>Tasks done</dt><dd>${s.tasks.filter((t) => t.checked).length}/${s.tasks.length}</dd></div>
      <div><dt>Sections to write</dt><dd>${s.missing.length}</dd></div>
      <div><dt>Decisions</dt><dd>${s.decisions.length}</dd></div>
      <div><dt>Discoveries</dt><dd>${s.discoveries.length}</dd></div></dl><//>
    ${s.writable ? html`<${Card} title="Add a note"><${NoteForm} spec=${s.id} onDone=${done} field=${field} /><//>` : null}`;
}

function Decision({ spec: s, approve, note }) {
  const noteButton = s.writable ? html`<button type="button" class="btn" onClick=${note} data-test="strip-note">Add a note</button>` : null;
  if (s.phase === "plans" && s.ready && !s.approved) {
    return html`<${DecisionStrip} data-test="decision-strip" title="Approve this spec and release it to build?"
      text=${`Every required section is written. ${s.can_approve ? "The store records your approval." : "Someone with the approver role decides."}`}
      actions=${html`${s.can_approve ? html`<button type="button" class="btn primary" data-test="approve" onClick=${approve}>Approve</button>` : null}${noteButton}`} />`;
  }
  if (s.waits && s.waits.kind === "decision") {
    return html`<${DecisionStrip} data-test="decision-strip" title="How should this spec go on?" text=${capital(s.waits.reason) + "."} actions=${noteButton} />`;
  }
  return null;
}

export function SpecView({ id, tick }) {
  const [notice, setNotice] = useState(null);
  const [asking, setAsking] = useState(false);
  const [tab, setTab] = useState("overview");
  const field = useRef(null);
  const spec = useResource(read("spec", { id }), tick);
  const s = spec.data;
  const done = (n) => { setNotice(n); spec.reload(); };
  const crumbs = [{ text: "Tasks" }, { text: "Board", href: viewHref("") },
    ...(s && s.epic ? [{ text: s.epic.title || "#" + s.epic.id, href: viewHref("epic:" + s.epic.id) }] : []), { text: `Task ${id}` }];
  const Body = { overview: Overview, tasks: TasksTab, decisions: DecisionsTab, records: RecordsTab }[tab];
  return html`<${Breadcrumb} items=${crumbs} />
    <${Notice} notice=${notice} onClose=${() => setNotice(null)} />
    <${ResourceView} resource=${spec}>${() => html`<div class="stack tasks-spec" data-test="spec-view">
      <${SpecHeader} spec=${s} />
      <${Decision} spec=${s} approve=${() => setAsking(true)} note=${() => field.current && field.current.focus()} />
      <${Tabs} label="Spec" current=${tab} onPick=${setTab} tabs=${[
        { id: "overview", text: "Overview" }, { id: "tasks", text: "Tasks", count: s.tasks.length },
        { id: "decisions", text: "Decisions", count: s.decisions.length }, { id: "records", text: "Records" }]} />
      <${Split} label="About this spec" detail=${html`<${Side} spec=${s} open=${setTab} done=${done} field=${field} />`}>
        <div class="stack" role="tabpanel" aria-label=${capital(tab)}><${Body} spec=${s} open=${setTab} /></div><//>
      ${asking ? html`<${ConfirmApproval} spec=${s} onDone=${done} onClose=${() => setAsking(false)} />` : null}</div>`}<//>`;
}

const StageChip = StageTag;
const Command = ({ cli }) => html`<${CodeBlock} text=${cli} data-test="view-cli" />`;

// ---- epics -----------------------------------------------------------------------------------------------------

export function EpicsView({ tick }) {
  const epics = useResource(read("epics"), tick);
  return html`<section data-test="epics-view">
    <${ResourceView} resource=${epics} isEmpty=${(d) => !d.epics.length} empty="No epic in this store.">${(d) => html`
      <ul class="epic-list">${d.epics.map((e) => html`<li><a href=${viewHref("epic:" + e.id)} data-epic=${e.id}>#${e.id} ${e.title}</a>
        <${StageChip} stage=${e.stage} /></li>`)}</ul>
      <${Command} cli=${d.cli} />`}<//></section>`;
}

const NODE = { w: 210, h: 58, gx: 70, gy: 18, top: 34 };

// Members on a grid (column = wave, row = order in the wave) with each "after" edge drawn as a path.
function EpicGraph({ epic }) {
  const columns = new Map();
  for (const m of epic.members) {
    const col = Math.max(0, (m.group || 1) - 1);
    if (!columns.has(col)) columns.set(col, []);
    columns.get(col).push(m);
  }
  const place = {};
  for (const [col, list] of columns) {
    list.forEach((m, row) => { place[m.label] = { x: col * (NODE.w + NODE.gx) + 8, y: NODE.top + row * (NODE.h + NODE.gy) }; });
  }
  const width = (Math.max(0, ...columns.keys()) + 1) * (NODE.w + NODE.gx) + 8;
  const height = NODE.top + Math.max(1, ...[...columns.values()].map((l) => l.length)) * (NODE.h + NODE.gy);
  const waves = Math.max(epic.waves.length, columns.size);
  return html`<svg class="epic-graph" data-test="epic-graph" viewBox=${`0 0 ${width} ${height}`} width=${width} height=${height}
      role="img" aria-label=${`Dependency graph of epic ${epic.id}`}>
    <defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
      <path d="M0,0 L10,5 L0,10 z" class="edge-head" /></marker></defs>
    ${Array.from({ length: waves }, (_, i) => html`<text class="wave-title" x=${i * (NODE.w + NODE.gx) + 8} y="18">
      ${epic.waves[i] ? `${i + 1}. ${epic.waves[i]}` : `Wave ${i + 1}`}</text>`)}
    ${epic.edges.filter((e) => place[e.from] && place[e.to]).map((e) => {
      const a = place[e.from], b = place[e.to];
      const x1 = a.x + NODE.w, y1 = a.y + NODE.h / 2, x2 = b.x, y2 = b.y + NODE.h / 2;
      const mid = (x1 + x2) / 2;
      return html`<path class="edge" data-edge=${`${e.from}->${e.to}`} marker-end="url(#arrow)"
        d=${`M${x1},${y1} C${mid},${y1} ${mid},${y2} ${x2 - 2},${y2}`} />`;
    })}
    ${epic.members.map((m) => {
      const p = place[m.label];
      const box = html`<g class=${"node" + (m.blocked ? " blocked" : "") + (m.done ? " done" : "")} data-member=${m.label}>
        <rect x=${p.x} y=${p.y} width=${NODE.w} height=${NODE.h} rx="8" />
        <text x=${p.x + 10} y=${p.y + 20} class="node-label">${m.label}${m.spec ? ` · #${m.spec}` : ""}</text>
        <text x=${p.x + 10} y=${p.y + 38} class="node-title">${m.title.length > 28 ? m.title.slice(0, 27) + "…" : m.title}</text>
        <text x=${p.x + 10} y=${p.y + 52} class="node-stage">${m.blocked ? "■ blocked" : m.done ? "✓ done" : m.stage || m.status || ""}</text>
      </g>`;
      return m.spec ? html`<a href=${viewHref("spec:" + m.spec)}>${box}</a>` : box;
    })}
  </svg>`;
}

export function EpicView({ id, tick }) {
  const epic = useResource(read("epic", { id }), tick);
  return html`<section class="tasks-epic" data-test="epic-view">
    <p><a href=${viewHref("epics")}>← Epics</a></p>
    <${ResourceView} resource=${epic}>${(e) => html`
      <header class="spec-head"><h2 data-test="epic-title">#${e.id} ${e.title}</h2><${StageChip} stage=${e.stage} /></header>
      <p data-test="progress">${e.progress.done}/${e.progress.total} done · ${e.progress.blocked} blocked · ${e.progress.ready} ready
        ${e.critical_path.length ? html` · critical path ${e.critical_path.join(" → ")}` : null}</p>
      <div class="graph-scroll"><${EpicGraph} epic=${e} /></div>
      <table class="members" data-test="members"><thead><tr><th>Member</th><th>Spec</th><th>Wave</th><th>Stage</th><th>After</th><th>State</th></tr></thead>
        <tbody>${e.members.map((m) => html`<tr data-member=${m.label} class=${m.blocked ? "blocked" : ""}>
          <td>${m.label} ${m.title}</td>
          <td>${m.spec ? html`<a href=${viewHref("spec:" + m.spec)}>#${m.spec}</a>` : "none"}</td>
          <td>${m.group || ""}</td><td>${m.stage || m.status || ""}</td><td>${m.after.join(", ") || "none"}</td>
          <td data-test="member-state">${m.blocked ? `■ blocked (waits on ${m.waiting_on.join(", ") || "a decision"})` : m.done ? "✓ done" : "open"}</td>
        </tr>`)}</tbody></table>
      <${Command} cli=${e.cli} />`}<//></section>`;
}

// ---- decide ----------------------------------------------------------------------------------------------------

export function DecideView({ tick }) {
  const [notice, setNotice] = useState(null);
  const [asking, setAsking] = useState(null);
  const [noting, setNoting] = useState("");
  const decide = useResource(read("decide"), tick);
  const done = (n) => { setNotice(n); setNoting(""); decide.reload(); };
  return html`<section data-test="decide-view">
    <${Notice} notice=${notice} onClose=${() => setNotice(null)} />
    <${ResourceView} resource=${decide} isEmpty=${(d) => !d.items.length} empty="Nothing waits for a decision.">${(d) => html`
      <ul class="decide-list">${d.items.map((item) => html`<li class="decide-item" data-spec=${item.spec} data-kind=${item.kind}>
        <div><a href=${viewHref("spec:" + item.spec)}>#${item.spec} ${item.title}</a>
          <span class="chip">${item.kind === "approval" ? "◕ approval" : "■ decision"}</span>
          <span class="muted">${item.reason}</span></div>
        ${d.writable ? html`<div class="decide-actions">
          ${d.can_approve && item.actions.includes("approve") ? html`<button type="button" class="btn primary" data-test="decide-approve"
            onClick=${() => setAsking(item)}>Approve</button>` : null}
          <button type="button" class="btn" data-test="decide-note" onClick=${() => setNoting(noting === item.spec ? "" : item.spec)}>Note</button>
        </div>` : null}
        ${noting === item.spec ? html`<${NoteForm} spec=${item.spec} onDone=${done} />` : null}
      </li>`)}</ul>
      ${asking ? html`<${Confirm} text=${`Approve #${asking.spec} "${asking.title}"? The store records your approval.`} action="Approve"
        onClose=${() => setAsking(null)}
        onConfirm=${async () => { try { await write("approve", { spec: asking.spec }); done({ kind: "ok", text: `#${asking.spec} approved.` }); } catch (e) { done(toNotice(e)); } }} />` : null}
      <${Command} cli=${d.cli} />`}<//></section>`;
}
