// The epics of the tasks screen: the list, and one epic with its key figures, its waves as groups of one table, the
// member in focus at the side and the graph of what waits on what.
import {
  html, useState, useRef, useLayoutEffect, useResource, ResourceView, PageHead, Card, Split, KpiRow, Kpi, SegBar, Table, Tag, CodeBlock, Behind,
  plural, route, atLeast, said,
} from "/static/js/kit.js";
import { Markdown } from "./markdown.js";
import { read, viewHref, StageTag, NotRead, capital, Progress, ageWord, ageTitle } from "./detail.js";

export function EpicsView({ panel, tick }) {
  const epics = useResource(read("epics"), tick);
  return html`<${PageHead} panel=${panel} title="Epics" crumbs=${[{ text: "Board", href: viewHref("") }]} lead="Specs that list other specs as their members." />
    <${Behind} resources=${[epics]} />
    <${ResourceView} resource=${epics} isEmpty=${(d) => !d.epics.length}
      empty=${epics.error ? "There was no epic at the last read that answered." : "No epic in this store."}>${(d) => html`<div class="stack" data-test="epics-view">
      <${Card} flush><${Table} rows=${d.epics} rowKey=${(e) => e.id} caption="Epics" columns=${[
        { key: "title", label: "Epic", render: (e) => html`<a class="strong-link" href=${viewHref("epic:" + e.id)} data-epic=${e.id}>${e.title}</a>` },
        { key: "id", label: "Id", render: (e) => html`<code>${e.id}</code>` },
        { key: "stage", label: "Stage", render: (e) => html`<${StageTag} stage=${e.stage} />` },
        { key: "phase", label: "Phase", render: (e) => (e.phase === "archive" ? "archived" : "open") }]} /><//>
      <${CodeBlock} text=${d.cli} data-test="view-cli" /></div>`}<//>`;
}

// ---- waves and members -----------------------------------------------------------------------------------------

const two = (n) => String(n).padStart(2, "0");

// The members by wave, in order. A store may repeat the number in the name ("2. Screens") or send nothing but it.
function wavesOf(epic) {
  const numbers = [...new Set([...epic.waves.map((_, i) => i + 1), ...epic.members.map((m) => m.group || 0)])].sort((a, b) => a - b);
  return numbers.map((n) => {
    const name = (epic.waves[n - 1] || "").replace(/^\d+(\.\s*|$)/, "");
    return { n, title: n === 0 ? "No wave" : name || `Wave ${n}`, members: epic.members.filter((m) => (m.group || 0) === n) };
  });
}

const BUILDING = ["approved", "executing"];
// The server classifies; only a member it calls blocked for a wait is told apart here.
const ASIDE = ["dropped", "unread", "unmerged"];  // the server's word stands: none of these is done or blocked
const kindOf = (m) => (ASIDE.includes(m.kind) ? m.kind
  : m.done ? "done" : m.blocked ? "blocked" : BUILDING.includes(m.stage) ? "building" : "open");
const partOf = (members) => members.filter((m) => m.kind !== "dropped");
const ASIDE_WORDS = { dropped: "Dropped", unread: "Not read", unmerged: "Not merged" };
const wordOf = (m) => ASIDE_WORDS[m.kind] || (m.done ? "Done" : m.blocked ? "Blocked" : "");

// A member whose blocked tasks were not read, though its state was.
const uncheckedOf = (members) => members.filter((m) => m.tasks_unread && ["open", "building", "unmerged"].includes(m.kind)).length;

// The counts of a bar: [tone, members, word, label]. A floor counts only what is certain: a member whose blocked tasks
// were not read may be blocked, so it is not surely building or not started.
function partsOf(members) {
  const unread = members.filter((m) => m.kind === "unread").length, unchecked = uncheckedOf(members);
  return [["ok", "done", "done"], ["accent", "building", "building"], ["pale", "open", "not started"], ["critical", "blocked", "blocked"],
    ["attention", "unmerged", "not merged"], ["neutral", "unread", "not read"]].map(([tone, kind, word]) => {
    const of = members.filter((m) => kindOf(m) === kind);
    const n = of.length;
    let label;
    if (kind === "done") label = said(n, unread, word);
    else if (kind === "blocked") label = n ? said(n, unread + unchecked, word) : undefined;
    else if ((kind === "building" || kind === "open") && n) {
      const sure = of.filter((m) => !m.tasks_unread).length;
      label = said(sure, unread || sure < n, word);
    }
    return [tone, n, word, label];
  });
}

function MemberTag({ m }) {
  if (m.kind === "dropped" || m.kind === "unread") return html`<${Tag}>${wordOf(m)}<//>`;
  if (m.kind === "unmerged") return html`<${Tag} tone="attention">${wordOf(m)}<//>`;
  if (m.done) return html`<${Tag} tone="ok">Done<//>`;
  if (m.blocked) return html`<${Tag} tone="critical">Blocked<//>`;
  return html`<${StageTag} stage=${m.stage || m.status} />`;
}

// The member's own boxes: a member that left the work, or was not read, says that instead of a figure.
function MemberProgress({ m }) {
  if (m.kind === "unread" || m.tasks_unread) return html`<span class="note" data-test="tasks-not-read" title=${m.tasks_unread || undefined}>not read</span>`;
  if (m.total === null || m.total === undefined) return html`<span class="note">—</span>`;
  return html`<${Progress} done=${m.checked} total=${m.total} stuck=${m.blocked} />`;
}

// Only an open spec has an age: a closed one, and one not read, show a dash.
function MemberAge({ m }) {
  return m.age_days === null || m.age_days === undefined ? html`<span class="note" data-test="member-age">—</span>`
    : html`<span class="note" data-test="member-age" title=${ageTitle(m.age_days)}>${ageWord(m.age_days)}</span>`;
}

function Wave({ wave, open, toggle, focus, setFocus }) {
  const done = wave.members.filter((m) => m.done).length;
  const parts = partsOf(wave.members);
  const listed = partOf(wave.members).length, dropped = wave.members.length - listed;
  // done and blocked are floors while a member that could change them was not read
  const unread = wave.members.filter((m) => m.kind === "unread").length, unchecked = uncheckedOf(wave.members);
  const rest = [...parts.filter(([, n, word]) => n && word !== "done").map(([, n, word, label]) => label ?? `${n} ${word}`),
    ...(unchecked ? [`tasks of ${unchecked} not read`] : []),
    ...(dropped ? [`${dropped} dropped`] : [])].join(" · ");
  return html`<tbody data-wave=${wave.n}><tr class="wave"><th colspan="7" scope="rowgroup"><button type="button" aria-expanded=${open} onClick=${toggle}>
      <span class="caret" aria-hidden="true">${open ? "▾" : "▸"}</span>
      <span class="wave-name"><span>${wave.n ? `WAVE ${two(wave.n)}` : "NO WAVE"}</span><strong>${wave.title}</strong></span>
      <span class="wave-bar"><${SegBar} parts=${parts} height=${6} empty="no specs" /><span>${listed ? `${atLeast(done, unread) ?? "—"} of ${plural(listed, "spec")}` : "no specs"}</span></span>
      <span class="wave-rest">${rest || (listed ? "all done" : "")}</span></button></th></tr>
    ${open ? wave.members.map((m) => html`<tr class=${"member" + (m.label === focus ? " selected" : "")} data-member=${m.label} key=${m.label}>
      <td>${m.spec ? html`<a href=${viewHref("spec:" + m.spec)} aria-label=${`Open #${m.spec}`}><code>${m.spec}</code></a>` : html`<code>${m.label}</code>`}</td>
      <td><button type="button" class="member-pick" aria-pressed=${m.label === focus} title=${m.title} onClick=${() => setFocus(m.label)}>${m.title}</button></td>
      <td data-test="member-state"><${MemberTag} m=${m} /></td>
      <td><${MemberProgress} m=${m} /></td>
      <td><${MemberAge} m=${m} /></td>
      <td class="member-after">${m.waiting_on.length ? html`<span class="ink-critical" data-test="member-waits">waits on ${m.waiting_on.join(", ")}</span>`
        : m.after.length ? `after ${m.after.join(", ")}` : ""}</td>
      <td>${m.waits ? html`<${Tag} tone="strong">Decide<//>` : html`<span class="note">${m.label}</span>`}</td></tr>`) : null}</tbody>`;
}

function Members({ waves, focus, setFocus }) {
  const [closed, setClosed] = useState([]);
  const toggle = (n) => setClosed(closed.includes(n) ? closed.filter((c) => c !== n) : [...closed, n]);
  return html`<${Card} flush data-test="members" title="Waves and specs" note="choose a spec to see it at the side" actions=${html`<span class="chips-row">
      <button type="button" class="btn btn-small" onClick=${() => setClosed([])}>Expand all</button>
      <button type="button" class="btn btn-small" onClick=${() => setClosed(waves.map((w) => w.n))}>Collapse all</button></span>`}>
    <div class="scroll-x"><table class="members"><caption class="sr-only">The specs of this epic by wave</caption>
      <colgroup><col class="col-id" /><col /><col class="col-state" /><col class="col-progress" /><col class="col-age" /><col class="col-after" /><col class="col-mark" /></colgroup>
      <thead><tr>${["Spec", "Title", "State", "Tasks done", "Age", "Depends on", "Waits for you"].map((h) => html`<th scope="col"><span class="sr-only">${h}</span></th>`)}</tr></thead>
      ${waves.map((w) => html`<${Wave} wave=${w} key=${w.n} open=${!closed.includes(w.n)} toggle=${() => toggle(w.n)} focus=${focus} setFocus=${setFocus} />`)}
    </table></div><//>`;
}

function Linked({ title, members, empty }) {
  return html`<div><h3>${title}</h3>${members.length ? html`<ul class="linked">${members.map((m) => html`<li><code>${m.label}</code>
    ${m.spec ? html`<a href=${viewHref("spec:" + m.spec)}>${m.title}</a>` : html`<span>${m.title}</span>`}<${MemberTag} m=${m} /></li>`)}</ul>`
    : html`<p class="note">${empty}</p>`}</div>`;
}

function Focus({ member: m, wave, epic, gantt }) {
  const critical = epic.critical_path.includes(m.label);
  return html`<${Card} class="card member-detail" data-test="member-detail">
    <div><span class="kicker-quiet">${m.label} · ${wordOf(m) || capital(m.stage || m.status || "unknown")}</span><h2>${m.title}</h2>
      <p class="note">${[m.spec ? `#${m.spec}` : "no spec yet", wave.title, critical ? "on the critical path" : ""].filter(Boolean).join(" · ")}</p>
      ${m.total !== null && m.total !== undefined || m.tasks_unread ? html`<p class="member-figures" data-test="member-figures"><${MemberProgress} m=${m} /><${MemberAge} m=${m} /></p>` : null}</div>
    <${Linked} title="Depends on" members=${epic.members.filter((x) => m.after.includes(x.label))} empty="Nothing." />
    <${Linked} title="Unblocks" members=${epic.members.filter((x) => x.after.includes(m.label))} empty="Nothing waits on it." />
    ${m.waits ? html`<div class="member-decision"><strong>Waiting for you: ${m.waits.reason}</strong>
      <a class="btn btn-small strong" href=${viewHref("spec:" + m.spec)}>Open the spec to decide</a></div>` : null}
    ${m.spec || gantt ? html`<p class="member-links">${m.spec ? html`<a href=${viewHref("spec:" + m.spec)}>Open the spec</a>` : null}
      ${gantt ? html`<a href=${route("portfolio", "gantt")}>See the Gantt</a>` : null}</p>` : null}<//>`;
}

// ---- the graph -------------------------------------------------------------------------------------------------

const NODE = { min: 150, max: 210, h: 74, gy: 24, top: 34 };
const GAP = { min: 44, max: 70 };
const LANE = { x: 5, y: 6 }; // between two runs side by side: vertical ones, then horizontal ones and arrow heads
const EDGE = { out: 16, into: 16, clear: 8 }; // from a node to its first lane, and past the last lane of a margin
const clip = (text, n) => (text.length > n ? text.slice(0, n - 1) + "…" : text);
const clamp = (value, low, high) => Math.max(low, Math.min(high, value));

// A title on at most two lines of ``size`` characters; the second line says when it was cut.
function twoLines(text, size) {
  if (text.length <= size) return [text];
  const space = text.lastIndexOf(" ", size);
  const cut = space > size / 2 ? space : size;
  return [text.slice(0, cut), clip(text.slice(cut).trim(), size)];
}

// A path through right-angle turns with rounded corners.
function rounded(points, radius = 6) {
  const toward = ([x, y], [tx, ty]) => {
    const length = Math.hypot(tx - x, ty - y);
    const step = Math.min(radius, length / 2) / (length || 1);
    return [x + (tx - x) * step, y + (ty - y) * step];
  };
  const turns = points.slice(1, -1).map((p, i) => `L${toward(p, points[i])} Q${p} ${toward(p, points[i + 2])}`);
  return `M${points[0]} ${turns.join(" ")} L${points[points.length - 1]}`;
}

// The index of ``key`` in the list kept under ``name``, added when it is new: each key has its own lane.
function lane(lists, name, key) {
  const list = (lists[name] ||= []);
  if (!list.includes(key)) list.push(key);
  return list.indexOf(key);
}
const lanes = (lists, name) => (lists[name] || []).length;

// Columns are waves and rows are the order inside a wave. Widths follow ``room``, down to a readable minimum.
// An edge never crosses a third node: its vertical runs stay beside the columns and its long runs between two rows.
// Edges from different specs never share a run: each takes a lane of its own, and the room grows with the lanes.
function layout(edges, waves, room) {
  const cell = {};
  waves.forEach((wave, col) => wave.members.forEach((m, row) => { cell[m.label] = { col, row }; }));
  const n = waves.length;
  // ``leaving`` lanes sit right of their column and ``arriving`` ones left of theirs; ``between`` lanes are under a row.
  const leaving = {}, arriving = {}, between = {}, slots = {};
  const routes = edges.filter((e) => cell[e.from] && cell[e.to]).map(({ from, to }) => {
    const a = cell[from], b = cell[to];
    const inside = a.col === b.col, next = b.col === a.col + 1, far = !inside && !next;
    const straight = next && a.row === b.row;
    // Where the arrow lands, off the middle of the node, where edges leave. Only a straight edge lands on the middle.
    let offset = 0;
    if (inside) {
      const side = a.row < b.row ? -1 : 1;
      offset = side * (2 * LANE.y + LANE.y * lane(slots, `${to} ${side}`, from));
    } else if (!straight) {
      const i = lane(slots, to, from);
      offset = (i % 2 ? 1 : -1) * LANE.y * (Math.floor(i / 2) + 1);
    }
    const route = { from, to, a, b, inside, far, offset };
    if (inside || far) route.out = lane(leaving, a.col, from);
    if (!inside && !straight) route.into = lane(arriving, b.col, from);
    if (far) {
      route.under = b.row > a.row ? b.row : b.row === a.row ? a.row + 1 : b.row + 1; // the row the run passes above
      route.run = lane(between, route.under, from);
    }
    return route;
  });

  const h = Math.max(NODE.h, ...routes.map((r) => 2 * Math.abs(r.offset) + 2 * LANE.y));
  const rows = Math.max(1, ...waves.map((wave) => wave.members.length));
  const below = (row) => Math.max(NODE.gy, LANE.y * (lanes(between, row) + 1)); // the room above ``row``
  const tops = [NODE.top];
  for (let row = 1; row <= rows; row += 1) tops.push(tops[row - 1] + h + below(row));

  const left = lanes(arriving, 0) ? EDGE.into + LANE.x * lanes(arriving, 0) : 8;
  const right = lanes(leaving, n - 1) ? EDGE.out + LANE.x * (lanes(leaving, n - 1) - 1) + EDGE.clear : 8;
  const free = (room || Infinity) - left - right;
  const gap = n > 1 ? clamp(Math.floor((free - n * NODE.max) / (n - 1)), GAP.min, GAP.max) : GAP.max;
  const gaps = waves.slice(1).map((_, i) =>
    Math.max(gap, EDGE.out + EDGE.into + LANE.x * (lanes(leaving, i) + lanes(arriving, i + 1))));
  const w = clamp(Math.floor((free - gaps.reduce((sum, g) => sum + g, 0)) / n), NODE.min, NODE.max);
  const x = (col) => gaps.slice(0, col).reduce((sum, g) => sum + w + g, left);

  function path({ from, to, a, b, inside, far, offset, out, into, under, run }) {
    const x1 = x(a.col) + w, y1 = tops[a.row] + h / 2, x2 = x(b.col), y2 = tops[b.row] + h / 2 + offset;
    const beside = x1 + EDGE.out + LANE.x * out, before = x2 - EDGE.into - LANE.x * into;
    if (inside) return rounded([[x1, y1], [beside, y1], [beside, y2], [x1 + 2, y2]]);
    if (far) {
      const across = tops[under] - below(under) / 2 + LANE.y * (run - (lanes(between, under) - 1) / 2);
      return rounded([[x1, y1], [beside, y1], [beside, across], [before, across], [before, y2], [x2 - 2, y2]]);
    }
    return rounded(into === undefined ? [[x1, y1], [x2 - 2, y2]] : [[x1, y1], [before, y1], [before, y2], [x2 - 2, y2]]);
  }

  return {
    w, h, x,
    width: x(n - 1) + w + right,
    height: tops[rows],
    at: (label) => ({ x: x(cell[label].col), y: tops[cell[label].row] }),
    edges: routes.map((r) => ({ key: `${r.from}->${r.to}`, d: path(r) })),
  };
}

// The waves as columns, with each "after" edge drawn from a spec to what waits on it.
function EpicGraph({ epic, waves }) {
  const box = useRef(null);
  const [room, setRoom] = useState(0);
  useLayoutEffect(() => {
    const measure = () => setRoom(box.current.clientWidth);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(box.current);
    return () => observer.disconnect();
  }, []);
  const g = layout(epic.edges, waves, room);
  const scrolls = room > 0 && g.width > room;
  const chars = Math.floor((g.w - 20) / 6.8);
  return html`${scrolls ? html`<p class="note graph-cue" data-test="graph-cue">${`Scroll sideways to see all ${plural(waves.length, "wave")} →`}</p>` : null}
    <div class="scroll-x" data-test="graph-scroll" ref=${box} ...${scrolls ? { tabindex: 0, role: "region", "aria-label": "Dependency graph, scrolls sideways" } : {}}>
    <svg class="epic-graph" data-test="epic-graph" viewBox=${`0 0 ${g.width} ${g.height}`} width=${g.width} height=${g.height}
      role="group" aria-label=${`Dependency graph of epic ${epic.id}`}>
    <defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
      <path d="M0,0 L10,5 L0,10 z" class="edge-head" /></marker></defs>
    ${waves.map((w, i) => html`<text class="wave-title" x=${g.x(i)} y="18">${clip(w.n ? `${w.n}. ${w.title}` : w.title, Math.floor(g.w / 7.5))}</text>`)}
    ${g.edges.map((e) => html`<path class="edge" key=${e.key} data-edge=${e.key} marker-end="url(#arrow)" d=${e.d} />`)}
    ${epic.members.map((m) => {
      const p = g.at(m.label);
      const node = html`<g class=${"node" + (m.blocked ? " blocked" : "") + (m.done ? " done" : "")} data-member=${m.label}><title>${m.title}</title>
        <rect x=${p.x} y=${p.y} width=${g.w} height=${g.h} rx="8" />
        <text x=${p.x + 10} y=${p.y + 18} class="node-label">${m.label}${m.spec ? ` · #${m.spec}` : ""}</text>
        ${twoLines(m.title, chars).map((line, i) => html`<text x=${p.x + 10} y=${p.y + 35 + i * 15}>${line}</text>`)}
        <text x=${p.x + 10} y=${p.y + 66} class="node-stage">${ASIDE.includes(m.kind) ? ASIDE_WORDS[m.kind].toLowerCase() : m.blocked ? "■ blocked" : m.done ? "✓ done" : m.stage || m.status || ""}</text>
      </g>`;
      return m.spec ? html`<a href=${viewHref("spec:" + m.spec)}>${node}</a>` : node;
    })}
  </svg></div>`;
}

// ---- one epic --------------------------------------------------------------------------------------------------

const POINTS = 3; // the validation points shown; the rest is one line that counts them

// What the epic is for, in the words of its own spec: the first paragraph of the proposal and the validation points.
function Goal({ resource }) {
  const spec = resource.data;
  if (!spec) return resource.error ? html`<${NotRead} what="The goal of this epic" reason=${resource.error.message} again=${resource.again} />` : null;
  const unread = spec.sections.find((s) => ["Proposal", "Validation", "Problem"].includes(s.heading) && s.state === "unread");
  if (unread) return html`<${NotRead} what="The goal of this epic" reason=${unread.reason} again=${resource.again} />`;
  const body = (heading) => (spec.sections.find((s) => s.heading === heading) || {}).body || "";
  const goal = (body("Proposal") || body("Problem")).trim().split(/\n\s*\n/)[0];
  const points = body("Validation").split("\n").filter((line) => line.startsWith("- "));
  if (!goal && !points.length) return null;
  return html`<${Card} class="card goal" data-test="goal">${goal ? html`<div><h2>Goal</h2><${Markdown} text=${goal} /></div>` : null}
    ${points.length ? html`<div><h2>Done when</h2><${Markdown} text=${points.slice(0, POINTS).join("\n")} />
      ${points.length > POINTS ? html`<p class="note">and ${points.length - POINTS} more in the epic's spec</p>` : null}</div>` : null}<//>`;
}

// What the table marks as blocked, a wait on another spec included; the store's own count leaves those waits out.
const blockedIn = (epic) => epic.members.filter((m) => kindOf(m) === "blocked").length;
// members that may wait or be blocked, unread
const hiddenIn = (epic) => (epic.progress.unchecked || 0) + (epic.progress.unread || 0);

function Figures({ epic: e, waves, stale }) {
  const closed = waves.filter((w) => partOf(w.members).length && partOf(w.members).every((m) => m.done)).length;
  const waiting = e.members.filter((m) => m.waits);
  const { done, total, ready } = e.progress;
  const readyFloor = atLeast(ready, e.progress.ready_partial);
  const blocked = blockedIn(e);
  const hidden = hiddenIn(e);
  const floor = atLeast(blocked, hidden);
  const unread = e.progress.unread || 0;  // an unchecked member is known not to be done
  const specsDone = atLeast(done, unread), wavesDone = atLeast(closed, unread);
  // one already blocked by a wait may still need a decision: every unfinished member not read counts here
  const unsure = e.members.filter((m) => !m.waits && !m.done && m.kind !== "dropped" && (m.kind === "unread" || m.tasks_unread)).length;
  const known = atLeast(waiting.length, unsure);
  const unseen = unsure ? `${plural(unsure, "spec")} not read` : "";
  return html`<${KpiRow} data-test="progress">
    <${Kpi} label="Specs done" value=${specsDone === null ? "—" : `${specsDone} of ${total}`}
      text=${unread ? `${plural(unread, "spec")} not read` : undefined}><${SegBar} parts=${partsOf(e.members)} /><//>
    <${Kpi} label="Waves done" value=${wavesDone === null ? "—" : `${wavesDone} of ${waves.length}`} text=${`${floor === null ? "blocked: not known" : `${floor} blocked`} · ${readyFloor === null ? "ready to start: not known" : `${readyFloor} ready to start`}`} />
    ${e.critical_path.length ? html`<${Kpi} label="Critical path" value=${plural(e.critical_path.length, "spec")} text=${e.critical_path.join(" → ")} />` : null}
    <div class=${"kpi" + (waiting.length ? " kpi-waits" : "")} data-test="epic-waits"><span class="kpi-label">Waiting for you</span>
      <span class="kpi-value">${known === null ? "Not known" : `${known} ${waiting.length === 1 ? "decision" : "decisions"}`}</span>
      <span class="kpi-text">${waiting.length ? [...waiting.map((m) => `#${m.spec} ${m.waits.kind}`), unseen].filter(Boolean).join(" · ")
        : unseen || (stale ? "nothing waited at the last read that answered" : "nothing waits")}</span></div><//>`;
}

export function EpicView({ panel, id, tick }) {
  const [picked, setPicked] = useState(null);
  const epic = useResource(read("epic", { id }), tick);
  const spec = useResource(read("spec", { id }), tick);
  const panels = useResource("/api/panels", 0);
  const crumbs = [{ text: "Epics", href: viewHref("epics") }];
  const e = epic.data;
  // the same wrapper and head as the loaded view, so the breadcrumb keeps the focus when the epic arrives
  if (!e) return html`<div class="stack tasks-epic"><${PageHead} panel=${panel} title=${`Epic ${id}`} crumbs=${crumbs} lead="" /><${ResourceView} resource=${epic} /></div>`;
  const gantt = Boolean(panels.data && panels.data.panels.some((p) => p.id === "portfolio"));
  const waves = wavesOf(e);
  const member = e.members.find((m) => m.label === picked) || e.members.find((m) => m.waits) || e.members.find((m) => !m.done && m.kind !== "dropped") || e.members[0];
  return html`<div class="stack tasks-epic" data-test="epic-view">
    <${PageHead} panel=${panel} title=${e.title} crumbs=${crumbs} lead=${`${plural(waves.length, "wave")} · ${plural(e.progress.total, "spec")}${e.progress.dropped ? ` · ${e.progress.dropped} dropped` : ""} · ${e.health.reason}`}
      badges=${html`<span class="tag tag-kind tag-dark">EPIC · ${e.id}</span><${StageTag} stage=${e.stage} />
        <${Tag} tone=${e.health.tone} data-test="epic-health" data-health=${e.health.key}>${e.health.label}<//>
        ${blockedIn(e) && e.health.key !== "blocked" ? html`<${Tag} tone="attention">${atLeast(blockedIn(e), hiddenIn(e))} blocked<//>` : null}`}
      actions=${html`${gantt ? html`<a class="btn" href=${route("portfolio", "gantt")}>Open the Gantt</a>` : null}
        <a class="btn" href=${viewHref("spec:" + e.id)}>Open the epic's spec</a>`} />
    <${Behind} resources=${[epic, spec]} />
    <${Figures} epic=${e} waves=${waves} stale=${Boolean(epic.error)} />
    <${Split} label="Spec in focus" detail=${html`${member ? html`<${Focus} member=${member} epic=${e} gantt=${gantt} wave=${waves.find((w) => w.members.includes(member))} />` : null}
        <${CodeBlock} text=${e.cli} data-test="view-cli" />`}>
      <${Goal} resource=${spec} />
      <${Members} waves=${waves} focus=${member && member.label} setFocus=${setPicked} />
      <${Card} title="Dependencies" note="an arrow goes from a spec to what waits on it"><${EpicGraph} epic=${e} waves=${waves} /><//><//></div>`;
}
