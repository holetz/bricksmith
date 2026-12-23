// The epics of the tasks screen: the list, and one epic with its key figures, its waves as groups of one table, the
// member in focus at the side and the graph of what waits on what.
import {
  html, useState, useRef, useLayoutEffect, useResource, ResourceView, Breadcrumb, PageHead, Card, Split, KpiRow, Kpi, SegBar, Table, Tag, CodeBlock, plural, route,
} from "/static/js/kit.js";
import { Markdown } from "./markdown.js";
import { read, viewHref, StageTag, capital } from "./detail.js";

export function EpicsView({ panel, tick }) {
  const epics = useResource(read("epics"), tick);
  return html`<${PageHead} panel=${panel} title="Epics" crumbs=${[{ text: "Board", href: viewHref("") }]} lead="Specs that list other specs as their members." />
    <${ResourceView} resource=${epics} isEmpty=${(d) => !d.epics.length} empty="No epic in this store.">${(d) => html`<div class="stack" data-test="epics-view">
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
const kindOf = (m) => (m.done ? "done" : m.blocked ? "blocked" : BUILDING.includes(m.stage) ? "building" : "open");
const partsOf = (members) => [["ok", "done", "done"], ["accent", "building", "building"], ["pale", "open", "not started"], ["critical", "blocked", "blocked"]]
  .map(([tone, kind, word]) => [tone, members.filter((m) => kindOf(m) === kind).length, word]);

function MemberTag({ m }) {
  if (m.done) return html`<${Tag} tone="ok">Done<//>`;
  if (m.blocked) return html`<${Tag} tone="critical">Blocked<//>`;
  return html`<${StageTag} stage=${m.stage || m.status} />`;
}

function Wave({ wave, open, toggle, focus, setFocus }) {
  const done = wave.members.filter((m) => m.done).length;
  const parts = partsOf(wave.members);
  const rest = parts.filter(([, n, word]) => n && word !== "done").map(([, n, word]) => `${n} ${word}`).join(" · ");
  return html`<tbody data-wave=${wave.n}><tr class="wave"><th colspan="5" scope="rowgroup"><button type="button" aria-expanded=${open} onClick=${toggle}>
      <span class="caret" aria-hidden="true">${open ? "▾" : "▸"}</span>
      <span class="wave-name"><span>${wave.n ? `WAVE ${two(wave.n)}` : "NO WAVE"}</span><strong>${wave.title}</strong></span>
      <span class="wave-bar"><${SegBar} parts=${parts} height=${6} /><span>${done} of ${plural(wave.members.length, "spec")}</span></span>
      <span class="wave-rest">${rest || "all done"}</span></button></th></tr>
    ${open ? wave.members.map((m) => html`<tr class=${"member" + (m.label === focus ? " selected" : "")} data-member=${m.label} key=${m.label}>
      <td>${m.spec ? html`<a href=${viewHref("spec:" + m.spec)} aria-label=${`Open #${m.spec}`}><code>${m.spec}</code></a>` : html`<code>${m.label}</code>`}</td>
      <td><button type="button" class="member-pick" aria-pressed=${m.label === focus} title=${m.title} onClick=${() => setFocus(m.label)}>${m.title}</button></td>
      <td data-test="member-state"><${MemberTag} m=${m} /></td>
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
      <colgroup><col class="col-id" /><col /><col class="col-state" /><col class="col-after" /><col class="col-mark" /></colgroup>
      <thead><tr>${["Spec", "Title", "State", "Depends on", "Waits for you"].map((h) => html`<th scope="col"><span class="sr-only">${h}</span></th>`)}</tr></thead>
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
    <div><span class="kicker-quiet">${m.label} · ${m.done ? "Done" : m.blocked ? "Blocked" : capital(m.stage || m.status || "unknown")}</span><h2>${m.title}</h2>
      <p class="note">${[m.spec ? `#${m.spec}` : "no spec yet", wave.title, critical ? "on the critical path" : ""].filter(Boolean).join(" · ")}</p></div>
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
const BEND = 28; // room past the last column for an edge inside that wave
const LANES = [0, -6, 6]; // offsets that keep two edges in one channel apart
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

// Columns are waves and rows are the order inside a wave. Widths follow ``room``, down to a readable minimum.
function layout(edges, waves, room) {
  const cell = {};
  waves.forEach((wave, col) => wave.members.forEach((m, row) => { cell[m.label] = { col, row }; }));
  const drawn = edges.filter((e) => cell[e.from] && cell[e.to]);
  const n = waves.length;
  const left = drawn.some((e) => cell[e.to].col < cell[e.from].col) ? 32 : 8;
  const right = drawn.some((e) => cell[e.from].col === n - 1 && cell[e.to].col === n - 1) ? BEND : 8;
  const free = (room || Infinity) - left - right;
  const gap = n > 1 ? clamp(Math.floor((free - n * NODE.max) / (n - 1)), GAP.min, GAP.max) : GAP.max;
  const w = clamp(Math.floor((free - (n - 1) * gap) / n), NODE.min, NODE.max);
  const x = (col) => left + col * (w + gap);
  const y = (row) => NODE.top + row * (NODE.h + NODE.gy);

  // An edge never crosses a third node: it stays in a column gap, or runs in the free room between two rows.
  const channels = {};
  function path({ from, to }) {
    const a = cell[from], b = cell[to];
    const x1 = x(a.col) + w, y1 = y(a.row) + NODE.h / 2, x2 = x(b.col), y2 = y(b.row) + NODE.h / 2;
    if (a.col === b.col) { // bends past the right side and ends beside, not on, the point where edges leave
      const end = y2 + (a.row < b.row ? -NODE.h / 4 : NODE.h / 4);
      return `M${x1},${y1} C${x1 + 30},${y1} ${x1 + 30},${end} ${x1 + 2},${end}`;
    }
    if (b.col === a.col + 1) return `M${x1},${y1} C${(x1 + x2) / 2},${y1} ${(x1 + x2) / 2},${y2} ${x2 - 2},${y2}`;
    const below = b.row > a.row ? b.row : b.row === a.row ? a.row + 1 : b.row + 1; // the row the channel runs above
    const sources = (channels[below] ||= []);
    if (!sources.includes(from)) sources.push(from);
    const run = y(below) - NODE.gy / 2 + LANES[sources.indexOf(from) % LANES.length];
    const out = x1 + 10 + (a.row % 3) * 5, into = x2 - 16 - (b.row % 3) * 5;
    return rounded([[x1, y1], [out, y1], [out, run], [into, run], [into, y2], [x2 - 2, y2]]);
  }

  return {
    w, x,
    width: x(n - 1) + w + right,
    height: y(Math.max(1, ...waves.map((wave) => wave.members.length))),
    at: (label) => ({ x: x(cell[label].col), y: y(cell[label].row) }),
    edges: drawn.map((e) => ({ key: `${e.from}->${e.to}`, d: path(e) })),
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
        <rect x=${p.x} y=${p.y} width=${g.w} height=${NODE.h} rx="8" />
        <text x=${p.x + 10} y=${p.y + 18} class="node-label">${m.label}${m.spec ? ` · #${m.spec}` : ""}</text>
        ${twoLines(m.title, chars).map((line, i) => html`<text x=${p.x + 10} y=${p.y + 35 + i * 15}>${line}</text>`)}
        <text x=${p.x + 10} y=${p.y + 66} class="node-stage">${m.blocked ? "■ blocked" : m.done ? "✓ done" : m.stage || m.status || ""}</text>
      </g>`;
      return m.spec ? html`<a href=${viewHref("spec:" + m.spec)}>${node}</a>` : node;
    })}
  </svg></div>`;
}

// ---- one epic --------------------------------------------------------------------------------------------------

const POINTS = 3; // the validation points shown; the rest is one line that counts them

// What the epic is for, in the words of its own spec: the first paragraph of the proposal and the validation points.
function Goal({ spec }) {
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

function Figures({ epic: e, waves }) {
  const closed = waves.filter((w) => w.members.length && w.members.every((m) => m.done)).length;
  const waiting = e.members.filter((m) => m.waits);
  const { done, total, ready } = e.progress;
  const blocked = blockedIn(e);
  return html`<${KpiRow} data-test="progress">
    <${Kpi} label="Specs done" value=${`${done} of ${total}`}><${SegBar} parts=${partsOf(e.members)} /><//>
    <${Kpi} label="Waves done" value=${`${closed} of ${waves.length}`} text=${`${blocked} blocked · ${ready} ready to start`} />
    ${e.critical_path.length ? html`<${Kpi} label="Critical path" value=${plural(e.critical_path.length, "spec")} text=${e.critical_path.join(" → ")} />` : null}
    <div class=${"kpi" + (waiting.length ? " kpi-waits" : "")} data-test="epic-waits"><span class="kpi-label">Waiting for you</span>
      <span class="kpi-value">${plural(waiting.length, "decision")}</span>
      <span class="kpi-text">${waiting.length ? waiting.map((m) => `#${m.spec} ${m.waits.kind}`).join(" · ") : "nothing waits"}</span></div><//>`;
}

export function EpicView({ panel, id, tick }) {
  const [picked, setPicked] = useState(null);
  const epic = useResource(read("epic", { id }), tick);
  const spec = useResource(read("spec", { id }), tick);
  const panels = useResource("/api/panels", 0);
  const crumbs = [{ text: "Epics", href: viewHref("epics") }];
  const e = epic.data;
  if (!e) return html`<${Breadcrumb} items=${[{ text: "Tasks" }, ...crumbs, { text: `Epic ${id}` }]} /><${ResourceView} resource=${epic} />`;
  const gantt = Boolean(panels.data && panels.data.panels.some((p) => p.id === "portfolio"));
  const waves = wavesOf(e);
  const member = e.members.find((m) => m.label === picked) || e.members.find((m) => m.waits) || e.members.find((m) => !m.done) || e.members[0];
  return html`<div class="stack tasks-epic" data-test="epic-view">
    <${PageHead} panel=${panel} title=${e.title} crumbs=${crumbs} lead=${`${plural(waves.length, "wave")} · ${plural(e.members.length, "spec")}`}
      badges=${html`<span class="tag tag-kind tag-dark">EPIC · ${e.id}</span><${StageTag} stage=${e.stage} />
        ${blockedIn(e) ? html`<${Tag} tone="attention">${blockedIn(e)} blocked<//>` : null}`}
      actions=${html`${gantt ? html`<a class="btn" href=${route("portfolio", "gantt")}>Open the Gantt</a>` : null}
        <a class="btn" href=${viewHref("spec:" + e.id)}>Open the epic's spec</a>`} />
    <${Figures} epic=${e} waves=${waves} />
    <${Split} label="Spec in focus" detail=${html`${member ? html`<${Focus} member=${member} epic=${e} gantt=${gantt} wave=${waves.find((w) => w.members.includes(member))} />` : null}
        <${CodeBlock} text=${e.cli} data-test="view-cli" />`}>
      ${spec.data ? html`<${Goal} spec=${spec.data} />` : null}
      <${Members} waves=${waves} focus=${member && member.label} setFocus=${setPicked} />
      <${Card} title="Dependencies" note="an arrow goes from a spec to what waits on it"><${EpicGraph} epic=${e} waves=${waves} /><//><//></div>`;
}
