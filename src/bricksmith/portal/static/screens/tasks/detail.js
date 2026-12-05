// The tasks screen's detail views (one spec, the epics, one epic, decide) and the pieces the board shares with them:
// the view links, the confirm dialog, the notice line, the stage chip and the write helper.
import { html, useState, useEffect, useRef, api, useResource, ResourceView } from "/static/js/kit.js";
import { Markdown, safeHref } from "./markdown.js";

const BASE = "/api/panels/tasks";
export const read = (name, params = {}) => {
  const query = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== "" && v != null)).toString();
  return `${BASE}/${name}${query ? "?" + query : ""}`;
};
export const write = (name, body) => api(`${BASE}/${name}`, { method: "POST", body });
export const viewHref = (view) => "#/tasks" + (view ? "/" + encodeURIComponent(view) : "");

const STAGE_SYMBOL = {
  captured: "○", proposed: "◔", designed: "◑", ready: "◕", approved: "●", executing: "↻", blocked: "■",
};
export function StageChip({ stage }) {
  const word = stage || "unknown";
  return html`<span class=${"chip stage-" + word} data-stage=${word}><span aria-hidden="true">${STAGE_SYMBOL[word] || "◇"}</span> ${word}</span>`;
}

// One line saying what happened: "ok" or "error" (a conflict is an error with its own message), always in words.
export function Notice({ notice, onClose }) {
  if (!notice) return null;
  return html`<div class=${"notice notice-" + notice.kind} role=${notice.kind === "error" ? "alert" : "status"}
      data-test=${notice.test || "notice"}>
    <strong>${notice.kind === "error" ? "Not done" : "Done"}</strong> ${notice.text}
    ${notice.href ? html` <a href=${notice.href}>Open</a>` : null}
    <button type="button" class="btn btn-small" onClick=${onClose} aria-label="Dismiss">×</button></div>`;
}

export function toNotice(error) {
  const conflict = error && error.status === 409;
  return { kind: "error", text: (error && error.message) || "The write failed.", test: conflict ? "conflict" : "notice" };
}

// A modal asking before a write; Escape or Cancel closes it without writing.
export function Dialog({ title, children, onClose, test = "dialog" }) {
  const box = useRef(null);
  useEffect(() => {
    const first = box.current && box.current.querySelector("input, textarea, button.primary");
    if (first) first.focus();
    const keys = (event) => { if (event.key === "Escape") onClose(); };
    window.addEventListener("keydown", keys);
    return () => window.removeEventListener("keydown", keys);
  }, []);
  return html`<div class="dialog-backdrop" onClick=${(e) => { if (e.target === e.currentTarget) onClose(); }}>
    <div class="dialog" role="dialog" aria-modal="true" aria-label=${title} data-test=${test} ref=${box}>
      <h2>${title}</h2>${children}</div></div>`;
}

export function Confirm({ text, action, onConfirm, onClose }) {
  const [busy, setBusy] = useState(false);
  const go = async () => { setBusy(true); try { await onConfirm(); } finally { setBusy(false); onClose(); } };
  return html`<${Dialog} title="Confirm" onClose=${onClose} test="confirm">
    <p>${text}</p>
    <div class="dialog-actions">
      <button type="button" class="btn primary" onClick=${go} disabled=${busy} data-test="confirm-yes">${action}</button>
      <button type="button" class="btn" onClick=${onClose} data-test="confirm-no">Cancel</button>
    </div><//>`;
}

export function Command({ cli }) {
  return cli ? html`<p class="view-cli muted">Same answer from the CLI: <code data-test="view-cli">${cli}</code></p>` : null;
}

function NoteForm({ spec, onDone }) {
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
    <label>Note for #${spec}<textarea rows="2" value=${text} onInput=${(e) => setText(e.target.value)}
      data-test="note-text" required></textarea></label>
    <button type="submit" class="btn" disabled=${busy || !text.trim()} data-test="note-save">Add note</button></form>`;
}

// ---- one spec --------------------------------------------------------------------------------------------------

export function SpecView({ id, tick }) {
  const [notice, setNotice] = useState(null);
  const [asking, setAsking] = useState(false);
  const spec = useResource(read("spec", { id }), tick);
  const done = (n) => { setNotice(n); spec.reload(); };
  return html`<section class="tasks-spec" data-test="spec-view">
    <p><a href=${viewHref("board")}>← Board</a></p>
    <${Notice} notice=${notice} onClose=${() => setNotice(null)} />
    <${ResourceView} resource=${spec}>${(s) => html`
      <header class="spec-head">
        <h2 data-test="spec-title">#${s.id} ${s.title}</h2>
        <${StageChip} stage=${s.stage} />
        ${s.approved ? html`<span class="chip">✓ approved</span>` : null}
      </header>
      <dl class="facts">
        <dt>Complexity</dt><dd>${s.complexity || "not set"}</dd>
        <dt>Assignee</dt><dd>${s.assignee || "nobody"}</dd>
        ${s.claimed ? html`<dt>Claimed</dt><dd data-test="claimed">◆ claimed by ${s.claimed}</dd>` : null}
        ${s.tags.length ? html`<dt>Tags</dt><dd>${s.tags.join(", ")}</dd>` : null}
        <dt>Ready</dt><dd>${s.ready ? "yes" : "no, missing: " + (s.missing.join(", ") || "unknown")}</dd>
        ${s.links.branch ? html`<dt>Branch</dt><dd><code data-test="branch">${s.links.branch}</code>${s.links.base ? ` from ${s.links.base}` : ""}</dd>` : null}
        ${s.links.pr ? html`<dt>Pull request</dt><dd><a href=${safeHref(s.links.pr)} target="_blank" rel="noopener noreferrer"
          data-test="pr-link">#${s.links.pr_number || "PR"}</a></dd>` : null}
      </dl>
      ${s.writable ? html`<div class="spec-actions">
        ${s.can_approve && s.ready && !s.approved ? html`<button type="button" class="btn primary" data-test="approve"
          onClick=${() => setAsking(true)}>Approve</button>` : null}
        <${NoteForm} spec=${s.id} onDone=${done} /></div>` : null}
      ${asking ? html`<${Confirm} text=${`Approve #${s.id} "${s.title}"? The store records your approval.`} action="Approve"
        onClose=${() => setAsking(false)}
        onConfirm=${async () => { try { await write("approve", { spec: s.id }); done({ kind: "ok", text: `#${s.id} approved.` }); } catch (e) { done(toNotice(e)); } }} />` : null}
      ${s.sections.map((sec) => html`<section class="spec-section" data-heading=${sec.heading}>
        <h3>${sec.heading}</h3>
        ${sec.body ? html`<${Markdown} text=${sec.body} level=${4} />`
          : html`<p class="muted">${sec.state === "absent" ? "Not written yet." : "Empty."}</p>`}
      </section>`)}
      <section class="spec-section" data-test="tasks-list"><h3>Tasks (${s.tasks.filter((t) => t.checked).length}/${s.tasks.length})</h3>
        ${s.tasks.length ? html`<ul class="checks">${s.tasks.map((t) => html`<li>
          <input type="checkbox" checked=${t.checked} disabled aria-label=${t.checked ? "done" : "open"} /> ${t.text}</li>`)}</ul>`
          : html`<p class="muted">No tasks yet.</p>`}</section>
      <section class="spec-section" data-test="discoveries"><h3>Discoveries</h3>
        ${s.discoveries.length ? html`<ul>${s.discoveries.map((d) => html`<li>${d}</li>`)}</ul>` : html`<p class="muted">None.</p>`}</section>
      <section class="spec-section" data-test="decisions"><h3>Decisions</h3>
        ${s.decisions.length ? html`<ul>${s.decisions.map((d) => html`<li>${d}</li>`)}</ul>` : html`<p class="muted">None recorded.</p>`}</section>
      <details class="spec-section"><summary>Records</summary>
        <pre class="md-code" data-test="records">${JSON.stringify(s.records, null, 2)}</pre></details>
      <${Command} cli=${s.cli} />`}<//>
  </section>`;
}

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
