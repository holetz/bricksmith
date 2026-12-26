// The "tasks" screen: the specs board (columns, filters, rank by drag or keyboard, capture), one spec, the epics, one
// epic and what waits for a decision. Views: "board" (default), "new" (the board with the capture dialog open),
// "spec:<id>", "epics", "epic:<id>", "decide". Each view draws its own head.
// Helpers live under /static/screens/tasks/ (the screen itself is served at /screens/tasks.js, so imports are absolute).
// A move changes rank only, after a confirm; a board that moved since it was loaded answers 409, shown and reloaded.
import {
  html, useState, useEffect, useResource, ResourceView, PageHead, FilterBar, Segmented, Select, SearchField, Tag, Dialog, Behind,
  plural, stylesheet, atLeast, press,
} from "/static/js/kit.js";
import { read, write, viewHref, capital, toNotice, isLost, WriteNotice, Confirm, SpecView, Progress, TasksUnread, ageWord, ageTitle } from "/static/screens/tasks/detail.js";
import { EpicsView, EpicView } from "/static/screens/tasks/epic.js";
import { DecideView } from "/static/screens/tasks/decide.js";

await stylesheet("/static/screens/tasks.css");
export const ownsHead = true;

// ---- one card --------------------------------------------------------------------------------------------------

function Card({ card, epic, index, count, writable, onMove, drag }) {
  return html`<li class=${"task-card" + (card.waits ? " waits" : "")} data-test="card" data-id=${card.id}
      draggable=${Boolean(writable)}
      onDragStart=${(e) => { e.dataTransfer.setData("text/plain", card.id); e.dataTransfer.effectAllowed = "move"; drag.start(card); }}
      onDragEnd=${() => drag.end()}
      onDragOver=${(e) => { if (drag.accepts(card)) e.preventDefault(); }}
      onDrop=${(e) => { e.preventDefault(); drag.drop(card); }}>
    <div class="card-top"><code>${card.id}</code><span class="card-pills">
      ${card.waits ? html`<${Tag} tone="strong" data-test="waits" title=${card.waits.reason}>Decide<//>` : null}
      ${card.blocked ? html`<${Tag} tone="critical" data-test="blocked"
        title=${card.blocked_tasks ? plural(card.blocked_tasks, "blocked task") : undefined}>Blocked<//>` : null}
      ${card.claimed ? html`<${Tag} tone="accent" data-test="claimed" title=${`claimed by ${card.claimed}`}>Agent active<//>` : null}</span></div>
    <a class="card-title" href=${viewHref("spec:" + card.id)} draggable="false">${card.title}</a>
    ${card.epic ? html`<span class="card-line">Epic · ${epic || "#" + card.epic}</span>` : null}
    ${card.tags.length ? html`<span class="card-tags">${card.tags.map((t) => html`<span>${t}</span>`)}</span>` : null}
    ${!card.started ? null : card.progress ? html`<${Progress} ...${card.progress} stuck=${card.blocked} />`
      : html`<span class="progress note" data-test="tasks-not-read">tasks not read</span>`}
    ${card.waiting_on.length ? html`<span class="card-note" data-test="waiting-on">waits on ${card.waiting_on.join(", ")}</span>` : null}
    <div class="card-foot"><span class="card-who"><strong>${card.assignee || "No assignee"}</strong>${card.claimed ? ` · ${card.claimed}` : ""}</span>
      <span class="card-when">${card.complexity ? html`<span title="complexity">${card.complexity}</span>` : null}
        ${card.age_days === null || card.age_days === undefined
          ? html`<span data-test="age" title="age not known: the source gave no creation day" aria-label="age not known">age —</span>`
          : html`<span data-test="age" title=${ageTitle(card.age_days)}>${ageWord(card.age_days)}</span>`}</span></div>
    ${writable ? html`<div class="card-moves">
      <button type="button" class="btn" disabled=${index === 0} aria-label=${`Move #${card.id} up`}
        data-test="move-up" onClick=${() => onMove(card, -1)}>↑</button>
      <button type="button" class="btn" disabled=${index === count - 1} aria-label=${`Move #${card.id} down`}
        data-test="move-down" onClick=${() => onMove(card, 1)}>↓</button></div>` : null}
  </li>`;
}

// ---- the columns -----------------------------------------------------------------------------------------------

const ALWAYS = ["captured", "ready", "approved", "executing"]; // the stages drawn even when they are empty
const SIZES = ["low", "medium", "high", "xhigh"];

// The same cards by another word of theirs. `key` names the column of a card and `title` what its head says.
const GROUPS = {
  stage: { text: "Stage" },
  complexity: { text: "Complexity", key: (c) => c.complexity || "", title: (k) => (k ? capital(k) : "Not set"), order: SIZES },
  epic: { text: "Epic", key: (c) => c.epic || "", title: (k, names) => (k ? names[k] || "#" + k : "No epic") },
  person: { text: "Person", key: (c) => c.assignee || "", title: (k) => k || "No assignee" },
};

function columnsOf(data, group, keep, names) {
  if (group === "stage") {
    return data.columns.map((c) => ({ id: c.stage, title: capital(c.stage), cards: c.cards.filter(keep) }))
      .filter((c) => c.cards.length || ALWAYS.includes(c.id));
  }
  const { key, title, order = [] } = GROUPS[group];
  const cards = data.columns.flatMap((c) => c.cards).filter(keep)
    .sort((a, b) => (a.rank ?? Infinity) - (b.rank ?? Infinity) || 0);
  const place = (k) => (k === "" ? order.length + 1 : order.includes(k) ? order.indexOf(k) : order.length);
  return [...new Set(cards.map(key))].sort((a, b) => place(a) - place(b) || a.localeCompare(b))
    .map((k) => ({ id: k || "none", title: title(k, names), cards: cards.filter((c) => key(c) === k) }));
}

// What the bar at the foot counts, and the cards each count shows when it is pressed.
// A count over tasks not all read is a floor; a floor of none says nothing, so it is said as not known.
const floor = (n, partial, one, many) => {
  const found = atLeast(n, partial);
  return found === null ? `${many}: not known` : `${found} ${n === 1 ? one : many}`;
};

const COUNTS = [
  ["waits", (n, partial) => floor(n, partial, "decision waits for you", "decisions wait for you"), (c) => Boolean(c.waits), "specs waiting for a decision"],
  ["claimed", (n) => plural(n, "active agent"), (c) => Boolean(c.claimed), "specs an agent is working on"],
  ["blocked", (n, partial) => floor(n, partial, "blocked", "blocked"), (c) => c.blocked, "blocked specs"],
  ["executing", (n) => `${n} executing`, (c) => c.stage === "executing", "specs in execution"],
];

function CaptureDialog({ onClose, onDone }) {
  const [title, setTitle] = useState("");
  const [problem, setProblem] = useState("");
  const [formKey] = useState(press); // one task for each time this form opens, however often it is sent
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [lost, setLost] = useState(false);
  const save = async (event) => {
    event.preventDefault();
    setBusy(true);
    try {
      const done = await write("capture", { title, problem, form_key: formKey });
      onDone({ kind: "ok", text: `Created #${done.spec}.`, href: viewHref("spec:" + done.spec) });
      onClose();
    } catch (e) {
      setError(e.message);
      setLost(isLost(e) && !e.offline); // sent once more, this form only gets the same answer
      setBusy(false);
    }
  };
  return html`<${Dialog} title="New task" onClose=${onClose} test="capture">
    <form onSubmit=${save} class="capture-form">
      <label>Title<input value=${title} maxlength="200" required data-test="capture-title"
        onInput=${(e) => setTitle(e.target.value)} /></label>
      <label>Problem<textarea rows="5" value=${problem} required data-test="capture-problem"
        onInput=${(e) => setProblem(e.target.value)}></textarea></label>
      ${error ? html`<p class="notice notice-error" role="alert">${error}</p>` : null}
      <div class="dialog-actions">
        <button type="button" class="btn" onClick=${onClose}>Cancel</button>
        <button type="submit" class="btn primary" disabled=${busy || lost || !title.trim() || !problem.trim()} data-test="capture-save">Create</button></div>
    </form><//>`;
}

// ---- the board -------------------------------------------------------------------------------------------------

function Board({ panel, tick, create }) {
  const [filters, setFilters] = useState({ epic: "", tag: "" });
  const [person, setPerson] = useState("");
  const [text, setText] = useState("");
  const [group, setGroup] = useState("stage");
  const [only, setOnly] = useState("");
  const [notice, setNotice] = useState(null);
  const [asking, setAsking] = useState(null);
  const [capturing, setCapturing] = useState(create);
  const [dragging, setDragging] = useState(null);
  const [held, setHeld] = useState(null); // the last board, so a filter change does not blank the screen
  const board = useResource(read("board", filters), tick);
  const data = board.data || (board.loading ? held : null);

  useEffect(() => { if (board.data) setHeld(board.data); }, [board.data]);
  useEffect(() => { if (create) setCapturing(true); }, [create]);
  // The "new" view is the board with the dialog open: closing it returns the address to the board.
  const close = () => { setCapturing(false); if (create) location.hash = viewHref(""); };

  const all = data ? data.columns.flatMap((c) => c.cards) : [];
  const names = Object.fromEntries((data ? data.epics : []).map((e) => [e.id, e.title]));
  const q = text.trim().toLowerCase();
  const picked = all.filter((c) => (!q || c.title.toLowerCase().includes(q) || `#${c.id}`.includes(q)) && (!person || c.assignee === person));
  const count = COUNTS.find(([id]) => id === only);
  const shown = new Set(picked.filter((c) => !count || count[2](c)).map((c) => c.id));
  const columns = data ? columnsOf(data, group, (c) => shown.has(c.id), names).filter((c) => !count || c.cards.length) : [];

  const ask = (card, target, place) => setAsking({ card, target, place });
  const columnOf = (card) => columns.find((c) => c.cards.some((x) => x.id === card.id));
  const move = (card, delta) => {
    const { cards } = columnOf(card);
    const target = cards[cards.findIndex((c) => c.id === card.id) + delta];
    if (target) ask(card, target, delta < 0 ? "before" : "after");
  };
  const drag = {
    start: (card) => setDragging(card),
    end: () => setDragging(null),
    accepts: (card) => Boolean(dragging && dragging.id !== card.id && columnOf(dragging) === columnOf(card)),
    drop: (target) => {
      if (!drag.accepts(target)) return;
      const order = columnOf(target).cards.map((c) => c.id);
      ask(dragging, target, order.indexOf(dragging.id) < order.indexOf(target.id) ? "after" : "before");
      setDragging(null);
    },
  };
  const confirmMove = async (formKey) => {
    const { card, target, place } = asking;
    try {
      const done = await write("rank", { spec: card.id, [place]: target.id, version: data.version, form_key: formKey });
      const still = done.detail && done.detail.changed && !done.detail.changed.length;
      setNotice({ kind: "ok", text: still ? `#${card.id} was already ${place} #${target.id}.` : `#${card.id} moved ${place} #${target.id}.` });
      board.reload();
    } catch (error) {
      setNotice(toNotice(error));
      board.again();
    }
  };
  const people = [...new Set([...all.map((c) => c.assignee).filter(Boolean), ...(person ? [person] : [])])].sort();

  return html`<div class="tasks-board" data-test="board">
    <${PageHead} panel=${panel} title="Board" lead="Open specs by stage, in rank order. A spec may belong to an epic." />
    <${Behind} resources=${[board]} />
    <${ResourceView} resource=${{ ...board, data }}>${(d) => html`
      <${FilterBar} data-test="filters">
        <${Segmented} label="Group by" value=${group} onPick=${setGroup} options=${Object.entries(GROUPS).map(([id, g]) => [id, g.text])} />
        <${Select} label="Epic" value=${filters.epic} all="All" data-test="filter-epic" options=${d.epics.map((e) => [e.id, e.title])}
          onPick=${(epic) => setFilters({ ...filters, epic })} />
        ${d.tags.length ? html`<${Select} label="Tag" value=${filters.tag} all="All" data-test="filter-tag" options=${d.tags.map((t) => [t, t])}
          onPick=${(tag) => setFilters({ ...filters, tag })} />` : null}
        ${people.length ? html`<${Select} label="Person" value=${person} all="All" data-test="filter-person" options=${people.map((p) => [p, p])}
          onPick=${setPerson} />` : null}
        <${SearchField} label="Filter by title or #id" placeholder="Title or #id" value=${text} onInput=${setText} data-test="filter-text" />
        ${d.writable ? html`<button type="button" class="btn primary" data-test="capture-open" onClick=${() => setCapturing(true)}>New task</button>` : null}
      <//>
      <${WriteNotice} notice=${notice} onClose=${() => setNotice(null)} />
      <${TasksUnread} missed=${d.tasks_unread} again=${board.again} />
      ${count ? html`<div class="filter-note" role="status" data-test="filter-note"><span>Showing <strong>${count[3]}</strong> · ${plural(shown.size, "card")}</span>
        <button type="button" class="btn btn-small" onClick=${() => setOnly("")}>Clear filter</button></div>` : null}
      ${columns.length ? html`<div class=${"columns" + (columns.length < 3 ? " columns-few" : "")}>${columns.map((column) => html`<section class="column"
          data-test="column" data-stage=${column.id} key=${column.id} aria-label=${`${column.title}: ${plural(column.cards.length, "spec")}`}>
        <div class="column-head"><span class=${"mark mark-" + (group === "stage" ? column.id : "plain")} aria-hidden="true"></span>
          <h2>${column.title}</h2><span class="num">${column.cards.length}</span></div>
        ${column.cards.length ? html`<ol class="cards">${column.cards.map((card, i) => html`<${Card} card=${card} epic=${names[card.epic]} index=${i} key=${card.id}
            count=${column.cards.length} writable=${d.writable} drag=${drag} onMove=${move} />`)}</ol>` : html`<p class="column-empty">No spec at this stage.</p>`}
      </section>`)}</div>` : html`<p class="column-empty">No spec matches these filters.</p>`}`}<//>
    ${asking ? html`<${Confirm} action="Move" onClose=${() => setAsking(null)} onConfirm=${confirmMove}
      text=${`Move #${asking.card.id} ${asking.place} #${asking.target.id}? This changes rank only; the stage stays ${asking.card.stage}.`} />` : null}
    ${capturing && data && data.writable ? html`<${CaptureDialog} onClose=${close} onDone=${(n) => { setNotice(n); board.reload(); }} />` : null}
  </div>
  ${data ? html`<div class="board-foot" role="group" aria-label="Board summary" data-test="board-foot">
    ${COUNTS.map(([id, say, test]) => html`<button type="button" data-count=${id} aria-pressed=${only === id}
      onClick=${() => setOnly(only === id ? "" : id)}>${say(all.filter(test).length, Boolean(data.tasks_unread))}</button>`)}
    <span class="board-foot-end">${board.data && board.error ? html`<span data-test="foot-behind">Counts of the last read that answered</span>` : null}
      <span data-test="shown">${shown.size} of ${data.total} specs</span>
      ${data.writable ? null : html`<span data-test="read-only">Read-only: ${data.store}</span>`}
      <a href=${viewHref("epics")}>Epics</a><a href=${viewHref("decide")}>Decision queue</a></span></div>` : null}`;
}

export default function TasksScreen({ panel, view, tick }) {
  const [name, arg] = (view || "board").split(/:(.*)/s);
  let body;
  if (name === "spec" && arg) body = html`<${SpecView} panel=${panel} id=${arg} tick=${tick} key=${arg} />`;
  else if (name === "epic" && arg) body = html`<${EpicView} panel=${panel} id=${arg} tick=${tick} key=${arg} />`;
  else if (name === "epics") body = html`<${EpicsView} panel=${panel} tick=${tick} />`;
  else if (name === "decide") body = html`<${DecideView} panel=${panel} tick=${tick} />`;
  else body = html`<${Board} panel=${panel} tick=${tick} create=${name === "new"} />`;
  return html`<div class="tasks" data-test="tasks" data-view=${name}>${body}</div>`;
}
