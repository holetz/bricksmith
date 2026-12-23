// The "tasks" screen: the specs board (stage columns, filters, rank by drag or keyboard, capture), one spec, the epics,
// one epic and what waits for a decision. Views: "board" (default), "new" (the board with the capture dialog open),
// "spec:<id>", "epics", "epic:<id>", "decide".
// Helpers live under /static/screens/tasks/ (the screen itself is served at /screens/tasks.js, so imports are absolute).
// A move changes rank only, after a confirm; a board that moved since it was loaded answers 409, shown and reloaded.
import { html, useState, useEffect, useResource, ResourceView, Dialog, Notice, stylesheet } from "/static/js/kit.js";
import {
  read, write, viewHref, StageChip, toNotice, Confirm, Command, SpecView, EpicsView, EpicView, DecideView,
} from "/static/screens/tasks/detail.js";

await stylesheet("/static/screens/tasks.css");

const TABS = [["board", "Board"], ["epics", "Epics"], ["decide", "Decide"]];

function Tabs({ current }) {
  return html`<nav class="tabs" aria-label="Tasks views">${TABS.map(([view, label]) => html`<a href=${viewHref(view)}
    aria-current=${current === view ? "page" : undefined} data-view=${view}>${label}</a>`)}</nav>`;
}

function Card({ card, index, count, writable, onMove, drag }) {
  return html`<li class=${"task-card" + (card.blocked ? " blocked" : "")} data-test="card" data-id=${card.id}
      draggable=${Boolean(writable)}
      onDragStart=${(e) => { e.dataTransfer.setData("text/plain", card.id); e.dataTransfer.effectAllowed = "move"; drag.start(card); }}
      onDragEnd=${() => drag.end()}
      onDragOver=${(e) => { if (drag.accepts(card)) e.preventDefault(); }}
      onDrop=${(e) => { e.preventDefault(); drag.drop(card); }}>
    <a class="card-title" href=${viewHref("spec:" + card.id)}><span class="muted">#${card.id}</span> ${card.title}</a>
    <div class="card-meta">
      ${card.complexity ? html`<span class="chip" title="complexity">${card.complexity}</span>` : null}
      ${card.epic ? html`<span class="chip" title="epic">epic #${card.epic}</span>` : null}
      ${card.assignee ? html`<span class="chip" title="assignee">@${card.assignee}</span>` : null}
      ${card.blocked ? html`<span class="chip marker-blocked" data-test="blocked">■ blocked${card.waiting_on.length ? ` on ${card.waiting_on.join(", ")}` : ""}</span>` : null}
      ${card.claimed ? html`<span class="chip marker-claimed" data-test="claimed">◆ claimed by ${card.claimed}</span>` : null}
      ${card.tags.map((t) => html`<span class="chip tag">${t}</span>`)}
    </div>
    ${writable ? html`<div class="card-moves">
      <button type="button" class="btn btn-small" disabled=${index === 0} aria-label=${`Move #${card.id} up`}
        data-test="move-up" onClick=${() => onMove(card, -1)}>↑</button>
      <button type="button" class="btn btn-small" disabled=${index === count - 1} aria-label=${`Move #${card.id} down`}
        data-test="move-down" onClick=${() => onMove(card, 1)}>↓</button></div>` : null}
  </li>`;
}

function Filters({ data, filters, setFilters }) {
  const [text, setText] = useState(filters.q);
  const submit = (e) => { e.preventDefault(); setFilters({ ...filters, q: text.trim() }); };
  return html`<form class="filters" onSubmit=${submit} data-test="filters">
    <label>Epic <select value=${filters.epic} data-test="filter-epic"
        onChange=${(e) => setFilters({ ...filters, epic: e.target.value })}>
      <option value="">All</option>
      ${data.epics.map((e) => html`<option value=${e.id}>#${e.id} ${e.title}</option>`)}</select></label>
    ${data.tags.length ? html`<label>Tag <select value=${filters.tag} data-test="filter-tag"
        onChange=${(e) => setFilters({ ...filters, tag: e.target.value })}>
      <option value="">All</option>${data.tags.map((t) => html`<option value=${t}>${t}</option>`)}</select></label>` : null}
    <label>Text <input type="search" value=${text} placeholder="title or #id" data-test="filter-text"
      onInput=${(e) => setText(e.target.value)} /></label>
    <button type="submit" class="btn">Filter</button>
    <span class="muted" data-test="shown">${data.shown} of ${data.total} specs</span>
  </form>`;
}

function CaptureDialog({ onClose, onDone }) {
  const [title, setTitle] = useState("");
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const save = async (event) => {
    event.preventDefault();
    setBusy(true);
    try {
      const done = await write("capture", { title, problem });
      onDone({ kind: "ok", text: `Created #${done.spec}.`, href: viewHref("spec:" + done.spec) });
      onClose();
    } catch (e) {
      setError(e.message);
      setBusy(false);
    }
  };
  return html`<${Dialog} title="New spec" onClose=${onClose} test="capture">
    <form onSubmit=${save} class="capture-form">
      <label>Title<input value=${title} maxlength="200" required data-test="capture-title"
        onInput=${(e) => setTitle(e.target.value)} /></label>
      <label>Problem<textarea rows="5" value=${problem} required data-test="capture-problem"
        onInput=${(e) => setProblem(e.target.value)}></textarea></label>
      ${error ? html`<p class="notice notice-error" role="alert">${error}</p>` : null}
      <div class="dialog-actions">
        <button type="submit" class="btn primary" disabled=${busy || !title.trim() || !problem.trim()} data-test="capture-save">Create</button>
        <button type="button" class="btn" onClick=${onClose}>Cancel</button></div>
    </form><//>`;
}

function Board({ tick, create }) {
  const [filters, setFilters] = useState({ epic: "", tag: "", q: "" });
  const [notice, setNotice] = useState(null);
  const [asking, setAsking] = useState(null);
  const [capturing, setCapturing] = useState(create);
  const [dragging, setDragging] = useState(null);
  const board = useResource(read("board", filters), tick);
  const data = board.data;

  useEffect(() => { if (create) setCapturing(true); }, [create]);
  // The "new" view is the board with the dialog open: closing it returns the address to the board.
  const close = () => { setCapturing(false); if (create) location.hash = viewHref(""); };
  const ask = (card, target, place) => setAsking({ card, target, place });
  const move = (column, card, delta) => {
    const index = column.cards.findIndex((c) => c.id === card.id);
    const target = column.cards[index + delta];
    if (target) ask(card, target, delta < 0 ? "before" : "after");
  };
  const columnOf = (card) => data.columns.find((c) => c.cards.some((x) => x.id === card.id));
  const drag = {
    start: (card) => setDragging(card),
    end: () => setDragging(null),
    accepts: (card) => Boolean(dragging && dragging.id !== card.id && columnOf(dragging) === columnOf(card)),
    drop: (target) => {
      if (!dragging || dragging.id === target.id || columnOf(dragging) !== columnOf(target)) return;
      const cards = columnOf(target).cards;
      const from = cards.findIndex((c) => c.id === dragging.id);
      const to = cards.findIndex((c) => c.id === target.id);
      ask(dragging, target, from < to ? "after" : "before");
      setDragging(null);
    },
  };
  const confirmMove = async () => {
    const { card, target, place } = asking;
    try {
      await write("rank", { spec: card.id, [place]: target.id, version: data.version });
      setNotice({ kind: "ok", text: `#${card.id} moved ${place} #${target.id}.` });
    } catch (error) {
      setNotice(toNotice(error));
    }
    board.reload();
  };

  return html`<section class="tasks-board" data-test="board">
    <${Notice} notice=${notice} onClose=${() => setNotice(null)} />
    <${ResourceView} resource=${board}>${(d) => html`
      <div class="board-bar">
        <${Filters} data=${d} filters=${filters} setFilters=${setFilters} />
        ${d.writable ? html`<button type="button" class="btn primary" data-test="capture-open"
          onClick=${() => setCapturing(true)}>New spec</button>` : html`<span class="muted" data-test="read-only">Read-only: ${d.store}</span>`}
      </div>
      <div class="columns">${d.columns.filter((c) => c.cards.length || ["captured", "ready", "approved", "executing"].includes(c.stage))
        .map((column) => html`<section class="column" data-test="column" data-stage=${column.stage}
            aria-label=${`${column.stage}: ${column.cards.length} specs`}>
          <h3><${StageChip} stage=${column.stage} /> <span class="muted">${column.cards.length}</span></h3>
          ${column.cards.length ? html`<ol class="cards">${column.cards.map((card, i) => html`<${Card} card=${card} index=${i}
              count=${column.cards.length} writable=${d.writable} drag=${drag}
              onMove=${(c, delta) => move(column, c, delta)} />`)}</ol>` : html`<p class="muted">None.</p>`}
        </section>`)}</div>
      <${Command} cli=${d.cli} />`}<//>
    ${asking ? html`<${Confirm} action="Move" onClose=${() => setAsking(null)} onConfirm=${confirmMove}
      text=${`Move #${asking.card.id} ${asking.place} #${asking.target.id}? This changes rank only; the stage stays ${asking.card.stage}.`} />` : null}
    ${capturing && data && data.writable ? html`<${CaptureDialog} onClose=${close} onDone=${(n) => { setNotice(n); board.reload(); }} />` : null}
  </section>`;
}

export default function TasksScreen({ view, tick }) {
  const [name, arg] = (view || "board").split(/:(.*)/s);
  let body;
  if (name === "spec" && arg) body = html`<${SpecView} id=${arg} tick=${tick} key=${arg} />`;
  else if (name === "epic" && arg) body = html`<${EpicView} id=${arg} tick=${tick} key=${arg} />`;
  else if (name === "epics") body = html`<${EpicsView} tick=${tick} />`;
  else if (name === "decide") body = html`<${DecideView} tick=${tick} />`;
  else body = html`<${Board} tick=${tick} create=${name === "new"} />`;
  const tab = name === "spec" ? "board" : name === "epic" ? "epics" : TABS.some(([v]) => v === name) ? name : "board";
  return html`<div class="tasks" data-test="tasks" data-view=${name}><${Tabs} current=${tab} />${body}</div>`;
}
