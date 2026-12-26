// A vista de um épico: selos, título, os números dele, o objetivo e o critério de pronto nas palavras da própria spec,
// as features que abrem as stories, o detalhe da feature escolhida ao lado e o grafo das dependências por onda.
import {
  html, useState, useRef, useLayoutEffect, useResource, ResourceView, Stale, Page, Card, Kpi, Pill, Tag, TypeTag, LevelTag, MilestoneChip, Dialog, Progress, SegBar, StepPill, STEP_WORD,
  ago, plural, shortDate, dayMonth, waveName, EffortTotals, may, RoleNote, HEALTH,
} from "/static/js/kit.js";
import { Markdown, inline } from "/static/screens/tarefas/markdown.js";
import { read, write, viewHref, Notice, Malformed, LEVEL_WORD } from "/static/screens/tarefas/detail.js";

const clip = (text, n) => (text.length > n ? text.slice(0, n - 1) + "…" : text);
const PART = { triage: "design", design: "design", build: "build", review: "build", done: "done", blocked: "blocked", unread: "unknown" };
const parts = (members) => ["done", "build", "design", "blocked", "unknown"].map((name) => [name, members.filter((m) => (PART[m.lane] || "design") === name).length]);
const ORDER = ["blocked", "build", "review", "unread", "design", "triage", "done"];
const unreadCount = (members) => members.filter((m) => m.lane === "unread").length;
const stepOf = (members) => ORDER.find((step) => members.some((m) => (m.lane || "triage") === step)) || "triage";

// ---- o grafo -------------------------------------------------------------------------------------------------

const NODE = { min: 150, max: 210, h: 74, gy: 24, top: 34 };
const GAP = { min: 44, max: 70 };
const LANE = { x: 5, y: 6 };                     // entre dois trechos lado a lado: verticais, e horizontais ou pontas
const EDGE = { out: 16, into: 16, clear: 8 };    // do nó à primeira faixa, e depois da última faixa de uma margem
const clamp = (value, low, high) => Math.max(low, Math.min(high, value));

// Um título em até duas linhas de `size` letras; a segunda diz quando foi cortada.
function twoLines(text, size) {
  if (text.length <= size) return [text];
  const space = text.lastIndexOf(" ", size);
  const cut = space > size / 2 ? space : size;
  return [text.slice(0, cut), clip(text.slice(cut).trim(), size)];
}

// Um caminho de ângulos retos com os cantos arredondados.
function rounded(points, radius = 6) {
  const toward = ([x, y], [tx, ty]) => {
    const length = Math.hypot(tx - x, ty - y);
    const step = Math.min(radius, length / 2) / (length || 1);
    return [x + (tx - x) * step, y + (ty - y) * step];
  };
  const turns = points.slice(1, -1).map((p, i) => `L${toward(p, points[i])} Q${p} ${toward(p, points[i + 2])}`);
  return `M${points[0]} ${turns.join(" ")} L${points[points.length - 1]}`;
}

// A posição de `key` na lista `name`, que ela entra se for nova: cada chave tem a sua faixa.
function laneOf(lists, name, key) {
  const list = (lists[name] ||= []);
  if (!list.includes(key)) list.push(key);
  return list.indexOf(key);
}
const lanes = (lists, name) => (lists[name] || []).length;

// Colunas são as ondas e linhas a ordem na onda; a largura do nó segue `room` até o mínimo legível. Uma aresta nunca
// cruza um terceiro nó: os trechos verticais ficam nos vãos entre colunas e os longos entre duas linhas, e specs
// diferentes nunca dividem um trecho, então os vãos crescem com as faixas.
function layout(edges, waves, room) {
  const cell = {};
  waves.forEach((wave, col) => wave.members.forEach((m, row) => { cell[m.label] = { col, row }; }));
  const n = waves.length;
  const leaving = {}, arriving = {}, between = {}, slots = {};   // à direita e à esquerda da coluna, acima da linha, na chegada
  const routes = edges.filter((e) => cell[e.from] && cell[e.to]).map(({ from, to }) => {
    const a = cell[from], b = cell[to];
    const inside = a.col === b.col, next = b.col === a.col + 1, far = !inside && !next;
    const straight = next && a.row === b.row;
    let offset = 0;   // onde a seta chega, fora do meio do nó: só a aresta reta chega no meio
    if (inside) {
      const side = a.row < b.row ? -1 : 1;
      offset = side * (2 * LANE.y + LANE.y * laneOf(slots, `${to} ${side}`, from));
    } else if (!straight) {
      const i = laneOf(slots, to, from);
      offset = (i % 2 ? 1 : -1) * LANE.y * (Math.floor(i / 2) + 1);
    }
    const route = { from, to, a, b, inside, far, offset };
    if (inside || far) route.out = laneOf(leaving, a.col, from);
    if (!inside && !straight) route.into = laneOf(arriving, b.col, from);
    if (far) {
      route.under = b.row > a.row ? b.row : b.row === a.row ? a.row + 1 : b.row + 1;   // a linha acima da qual ela passa
      route.run = laneOf(between, route.under, from);
    }
    return route;
  });

  const h = Math.max(NODE.h, ...routes.map((r) => 2 * Math.abs(r.offset) + 2 * LANE.y));
  const rows = Math.max(1, ...waves.map((wave) => wave.members.length));
  const above = (row) => Math.max(NODE.gy, LANE.y * (lanes(between, row) + 1));
  const tops = [NODE.top];
  for (let row = 1; row <= rows; row += 1) tops.push(tops[row - 1] + h + above(row));

  const left = lanes(arriving, 0) ? EDGE.into + LANE.x * lanes(arriving, 0) : 8;
  const right = lanes(leaving, n - 1) ? EDGE.out + LANE.x * (lanes(leaving, n - 1) - 1) + EDGE.clear : 8;
  const free = (room || Infinity) - left - right;
  const gap = n > 1 ? clamp(Math.floor((free - n * NODE.max) / (n - 1)), GAP.min, GAP.max) : GAP.max;
  const gaps = waves.slice(1).map((_, i) =>
    Math.max(gap, EDGE.out + EDGE.into + LANE.x * (lanes(leaving, i) + lanes(arriving, i + 1))));
  const w = clamp(Math.floor((free - gaps.reduce((sum, g) => sum + g, 0)) / n), NODE.min, NODE.max);
  const x = (col) => gaps.slice(0, col).reduce((sum, g) => sum + w + g, left);

  function path({ a, b, inside, far, offset, out, into, under, run }) {
    const x1 = x(a.col) + w, y1 = tops[a.row] + h / 2, x2 = x(b.col), y2 = tops[b.row] + h / 2 + offset;
    const beside = x1 + EDGE.out + LANE.x * out, before = x2 - EDGE.into - LANE.x * into;
    if (inside) return rounded([[x1, y1], [beside, y1], [beside, y2], [x1 + 2, y2]]);
    if (far) {
      const across = tops[under] - above(under) / 2 + LANE.y * (run - (lanes(between, under) - 1) / 2);
      return rounded([[x1, y1], [beside, y1], [beside, across], [before, across], [before, y2], [x2 - 2, y2]]);
    }
    return rounded(into === undefined ? [[x1, y1], [x2 - 2, y2]] : [[x1, y1], [before, y1], [before, y2], [x2 - 2, y2]]);
  }

  return { w, h, x, width: x(n - 1) + w + right, height: tops[rows],
    at: (label) => ({ x: x(cell[label].col), y: tops[cell[label].row] }),
    edges: routes.map((r) => ({ from: r.from, to: r.to, d: path(r) })) };
}

const nodeState = (m) => (m.dropped ? "abandonada" : m.waiting_on.length ? "■ espera " + m.waiting_on.join(", ") : m.done ? "✓ concluída" : STEP_WORD[m.lane] || "Sem spec");

// O nó que o teclado alcança entra inteiro na parte visível; com o mouse nada se mexe, para o clique não errar o alvo.
const reveal = ({ currentTarget: node }) => { if (node.matches(":focus-visible")) node.scrollIntoView({ block: "nearest", inline: "nearest" }); };

// As ondas como colunas, com cada aresta "after" de uma spec até a que espera por ela.
function EpicGraph({ epic }) {
  const box = useRef(null);
  const [room, setRoom] = useState(0);
  useLayoutEffect(() => {
    const measure = () => setRoom(box.current.clientWidth);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(box.current);
    return () => observer.disconnect();
  }, []);
  const g = layout(epic.edges, epic.groups, room);
  const scrolls = room > 0 && g.width > room;
  const chars = Math.floor((g.w - 20) / 6.8);
  const path = epic.critical_path;
  const hot = (e) => path.includes(e.from) && path[path.indexOf(e.from) + 1] === e.to;
  return html`${scrolls ? html`<p class="note graph-cue" data-test="graph-cue">${epic.groups.length > 1 ? `Role para o lado para ver as ${epic.groups.length} ondas →` : "Role para o lado para ver o grafo inteiro →"}</p>` : null}
    <div class="scroll-x" data-test="graph-scroll" ref=${box} ...${scrolls ? { tabindex: 0, role: "region", "aria-label": "Grafo de dependências, rola para o lado" } : {}}>
    <svg class="epic-graph" data-test="epic-graph" viewBox=${`0 0 ${g.width} ${g.height}`} width=${g.width} height=${g.height}
      role="group" aria-label=${`Grafo de dependências da spec ${epic.id}`}>
    <defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerUnits="userSpaceOnUse" markerWidth="10" markerHeight="10" orient="auto-start-reverse">
      <path d="M0,0 L10,5 L0,10 z" class="edge-head" /></marker></defs>
    ${epic.groups.map((wave, i) => html`<text class="wave-title" x=${g.x(i)} y="18"><title>${waveName(wave)}</title>${clip(waveName(wave), Math.floor(g.w / 7.5))}</text>`)}
    ${[...g.edges].sort((a, b) => hot(a) - hot(b)).map((e) => html`<path class=${"edge" + (hot(e) ? " critical" : "")} key=${`${e.from}->${e.to}`} data-edge=${`${e.from}->${e.to}`}
      marker-end="url(#arrow)" d=${e.d} />`)}
    ${epic.groups.flatMap((wave) => wave.members).map((m) => {
      const p = g.at(m.label);
      const node = html`<g class=${"node" + (m.lane === "blocked" ? " blocked" : "") + (m.done ? " done" : "") + (path.includes(m.label) ? " critical" : "")}
          data-member=${m.label}><title>${m.title}</title>
        <rect x=${p.x} y=${p.y} width=${g.w} height=${g.h} rx="8" />
        <text x=${p.x + 10} y=${p.y + 18} class="node-label">${m.label}${m.spec ? ` · #${m.spec}` : ""}</text>
        ${twoLines(m.title, chars).map((line, i) => html`<text x=${p.x + 10} y=${p.y + 35 + i * 15} class="node-title">${line}</text>`)}
        <text x=${p.x + 10} y=${p.y + 66} class="node-stage">${clip(nodeState(m), chars)}</text>
      </g>`;
      const name = `${m.label}${m.spec ? ` · #${m.spec}` : ""} ${m.title}, ${nodeState(m).replace("■ ", "").replace("✓ ", "")}`;
      return m.spec ? html`<a href=${viewHref("spec:" + m.spec)} aria-label=${name} onFocus=${reveal}>${node}</a>` : html`<g role="img" aria-label=${name}>${node}</g>`;
    })}
  </svg></div>`;
}

// "Depende de" ou "Libera": cada spec com a etapa em que está, quando ela é deste épico.
function Ties({ title, list, steps, empty }) {
  return html`<div data-test="ties"><h3>${title}</h3>${list.length ? html`<ul class="ties">${list.map((t) => html`<li>${t.id ? html`<a href=${viewHref("spec:" + t.id)}>${t.title}</a>` : html`<span>${t.title}</span>`}
    ${steps[t.id] ? html`<${StepPill} step=${steps[t.id]} />` : null}</li>`)}</ul>` : html`<p class="note">${empty}</p>`}</div>`;
}
const BOTH = (m, steps) => html`<${Ties} title="Depende de" list=${m.depends_on} steps=${steps} empty="Não depende de nada." />
  <${Ties} title="Libera" list=${m.frees} steps=${steps} empty="Nada espera por ela." />`;

function Member({ m, steps }) {
  const [open, setOpen] = useState(false);
  return html`<div class=${"member" + (open ? " selected" : "")} data-member=${m.label}>
    <button type="button" class="fold" aria-expanded=${Boolean(open)} aria-label=${`Dependências de ${m.title}`} title="Do que depende e o que libera" onClick=${() => setOpen(!open)}>${open ? "▾" : "▸"}</button>
    <span><span class="marco-id"><code>${m.spec || m.label}</code>${m.level === "release" ? html`<${LevelTag} level="release" />` : null}<${TypeTag} id=${m.type_id} name=${m.type} /></span>${m.spec ? html`<a href=${viewHref("spec:" + m.spec)}>${m.title}</a>` : html`<strong>${m.title}</strong>`}
      ${(m.milestones || []).length ? html`<span class="card-marcos">${m.milestones.map((x) => html`<${MilestoneChip} milestone=${x} />`)}</span>` : null}</span>
    <span data-test="member-state">${m.dropped ? html`<${Tag} tone="outline">Abandonada<//>` : html`<${StepPill} step=${m.lane} />`}</span>
    <span class="note">${m.team ? html`<strong>${m.team}</strong><br />` : null}${m.assignee || (m.done || m.dropped || m.lane === "unread" ? "" : "Sem responsável")}</span>
    <span>${m.tasks ? html`<${Progress} ...${m.tasks} tone=${m.lane === "blocked" ? "blocked" : m.done ? "done" : "build"} unit="tasks" />` : m.done ? html`<${SegBar} parts=${[["done", 1]]} thin label="concluída" />` : null}</span>
    <span class="age">${ago(m.age_days)}</span></div>
    ${open ? html`<div class="member-ties" data-ties=${m.label}>${BOTH(m, steps)}</div>` : null}`;
}

const daysLeft = (iso) => {
  const now = new Date();   // o dia de quem olha, não o de UTC
  const n = Math.round((Date.parse(iso) - Date.UTC(now.getFullYear(), now.getMonth(), now.getDate())) / 86_400_000);
  return n > 0 ? ` · faltam ${plural(n, "dia", "dias")}` : "";
};
const range = (a, b) => (a ? (a === b ? dayMonth(a) : `${dayMonth(a)} a ${dayMonth(b)}`) : "");

// Uma feature (ou o grupo das stories sem feature) que abre as suas stories.
function Feature({ id, kicker, title, lane, stories, steps, team, dates, open, selected, onToggle, onPick, onAdd }) {
  const work = stories.filter((s) => s.level !== "release" && !s.dropped);
  const done = work.filter((s) => s.done).length;
  const share = work.length ? Math.round((done / work.length) * 100) : 0;
  return html`<div class=${"wave" + (selected ? " selected" : "")} data-feature=${id}>
      <button type="button" class="fold" aria-expanded=${open} aria-label=${`${open ? "Recolher" : "Abrir"} ${title}`} onClick=${onToggle}>${open ? "▾" : "▸"}</button>
      <button type="button" class="wave-pick" aria-pressed=${selected} onClick=${onPick}>
        <span><span class="kicker">${kicker}</span><strong>${title}</strong></span>
        ${lane === "dropped" ? html`<${Tag} tone="outline">Abandonada<//>` : html`<${StepPill} step=${lane} />`}
        <span><${SegBar} parts=${parts(work)} thin /><span class="sub">${done} de ${plural(work.length, "story", "stories")} · ${share}%${unreadCount(work) ? ` · ${plural(unreadCount(work), "não lida", "não lidas")}` : ""}</span></span>
        <span class="sub">${team ? html`<strong>${team}</strong><br />` : null}${dates}</span></button>
      ${onAdd ? html`<button type="button" class="btn btn-small" onClick=${onAdd}>+ story</button>` : null}</div>
    ${open ? stories.map((s) => html`<${Member} m=${s} steps=${steps} key=${s.label} />`) : null}`;
}

function FeatureDetail({ feature, number, steps }) {
  return html`<${Card} data-test="feature-detail"><div class="stack">
    <div><span class="kicker">FEATURE ${String(number).padStart(2, "0")} · ${feature.dropped ? "Abandonada" : STEP_WORD[feature.lane] || "Sem etapa"}</span><h2>${feature.title}</h2>
      <span class="note">${[feature.team, feature.assignee, range(feature.start, feature.end)].filter(Boolean).join(" · ")}</span></div>
    ${feature.about ? html`<${Markdown} text=${feature.about} />` : null}
    ${feature.criteria.length || feature.criteria_text ? html`<div><h3>Critérios de aceite</h3>${feature.criteria.length
      ? html`<ul class="criteria">${feature.criteria.map((c) => html`<li><input type="checkbox" checked=${c.done} disabled aria-label=${c.done ? "feito" : "em aberto"} />${inline(c.text)}</li>`)}</ul>`
      : html`<${Markdown} text=${feature.criteria_text} />`}</div>` : null}
    ${BOTH(feature, steps)}
    ${feature.waiting.map((w) => html`<div class="decision"><div class="decision-text"><strong>${w.kind === "question" ? "Responder" : "Decidir"}: ${w.title}</strong><p>#${w.spec} · ${w.reason}</p></div>
      <a class="btn btn-small btn-accent" href=${viewHref("spec:" + w.spec)}>Abrir a story</a></div>`)}
    <p class="note"><a href=${viewHref("spec:" + feature.spec)}>Abrir a feature</a> · <a href=${viewHref("board")}>Ver stories no board</a> · <a href="#/portfolio/gantt">Ver no Gantt</a></p></div><//>`;
}

// Stories por time e quem está nelas; quem passa do limite de épicos nesta semana é nomeado.
function Teams({ teams }) {
  if (!teams.length) return null;
  return html`<${Card} data-test="epic-teams"><header class="card-head start"><h2>Times no épico</h2>
      <span class="note">stories por time e quem está tocando · a carga de cada pessoa fica no Gantt, visão Carga</span></header>
    <div class="epic-teams">${teams.map((t) => html`<div class=${"epic-team" + (t.busy.length ? " busy" : "")} key=${t.name}>
      <strong>${t.name}${t.lead ? " · lidera" : ""}</strong>
      <span>${plural(t.total, "story", "stories")} · ${plural(t.done, "concluída", "concluídas")}${t.releases ? ` · ${plural(t.releases, "release", "releases")}` : ""}</span>
      <span class="team-track"><span style=${{ width: (t.total ? Math.round((t.done / t.total) * 100) : 0) + "%" }}></span></span>
      <span class="note">${t.people.join(", ")}</span>
      ${t.busy.map((p) => html`<a href="#/portfolio/gantt">${p.name} está em ${p.epics} épicos nesta semana (limite ${p.limit}) · ver carga</a>`)}</div>`)}</div><//>`;
}

// Nova story (solta no épico ou numa feature) e nova feature, que nasce com a primeira story.
function NewChild({ ask, epic, onClose, onDone }) {
  const feature = ask.kind === "feature";
  const [values, setValues] = useState({ title: "", story: "", problem: "", subject: epic.default_subject });
  const [formKey] = useState(() => crypto.randomUUID());   // reenviar este formulário não cria outra spec
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [written, setWritten] = useState(false);   // parte já gravada: reenviar criaria outra
  const set = (name) => (event) => setValues({ ...values, [name]: event.target.value });
  const save = async (event) => {
    event.preventDefault();
    setBusy(true);
    try {
      const made = await write("child-new", { parent: ask.parent, kind: ask.kind, ...values, form_key: formKey });
      onDone({ kind: "ok", text: `Criada a #${made.spec}.`, href: viewHref("spec:" + made.spec) });
      onClose();
    } catch (e) {
      setError(e.message);
      setWritten(Boolean(e.body && e.body.created));
      setBusy(false);
    }
  };
  const ready = values.title.trim() && values.problem.trim() && (!feature || values.story.trim())
    && (!epic.subjects.length || values.subject || epic.default_subject);
  return html`<${Dialog} title=${feature ? "Nova feature" : "Nova story"} onClose=${onClose} test="child-new"><form class="form" onSubmit=${save}>
    <p class="note">${feature ? `No épico ${epic.title}. Uma feature é a spec que lista stories, então ela nasce com a primeira.` : `Em ${ask.title}.`}</p>
    <label>Título<input type="text" value=${values.title} onInput=${set("title")} required /></label>
    ${feature ? html`<label>Primeira story<input type="text" value=${values.story} onInput=${set("story")} required /></label>` : null}
    <label>Problema<textarea rows="4" value=${values.problem} onInput=${set("problem")} required></textarea></label>
    ${epic.subjects.length ? html`<label>Assunto<select value=${values.subject} onChange=${set("subject")} required=${!epic.default_subject}>
      <option value="">${epic.default_subject ? "Padrão do store" : "Escolha"}</option>
      ${epic.subjects.map((s) => html`<option value=${s.id}>${s.name}</option>`)}</select></label>` : null}
    ${error ? html`<p class="notice notice-error" role="alert">${error}</p>` : null}
    <div class="dialog-actions"><button type="button" class="btn" onClick=${onClose}>Cancelar</button>
      <button type="submit" class="btn primary" disabled=${busy || written || !ready}>Criar</button></div></form><//>`;
}

export function EpicView({ id, tick }) {
  const [closed, setClosed] = useState([]);
  const [chosen, setChosen] = useState(null);
  const [running, setRunning] = useState(false);
  const [ask, setAsk] = useState(null);
  const [notice, setNotice] = useState(null);
  const epic = useResource(read("epic", { id }), tick);
  const e = epic.data;
  const crumbs = [{ text: "Specs" }, { text: "Portfólio", href: "#/portfolio" }, { text: e ? e.title : `Épico ${id}` }];
  if (!e) return html`<${Page} crumbs=${crumbs}><${ResourceView} resource=${epic} /><//>`;
  const waves = e.groups.map((g) => {
    const members = e.members.filter((m) => (m.group || 0) === g.wave);
    return { ...g, members, due: members.map((m) => m.due).filter(Boolean).sort().pop() || "" };
  });
  const isDone = (w) => w.members.length > 0 && w.members.every((m) => m.done || m.dropped);
  const [health, tone] = HEALTH[e.health.key];
  const adds = e.writable && may(e, "tarefas/child-new");
  const groups = [...e.features.map((f, n) => ({ id: f.spec, kicker: `FEATURE ${String(n + 1).padStart(2, "0")}`, title: f.title, lane: f.lane, stories: f.stories, team: f.team, dates: range(f.start, f.end), feature: f })),
    ...(e.loose_stories.length ? [{ id: "none", kicker: "SEM FEATURE", title: "Stories soltas do épico", lane: stepOf(e.loose_stories.filter((s) => !s.dropped)), stories: e.loose_stories, team: "", dates: "" }] : [])];
  const picked = e.features.find((f) => f.spec === chosen) || e.features.find((f) => f.lane !== "done" && !f.dropped) || e.features[0];
  const listed = groups.flatMap((g) => g.stories);
  const steps = Object.fromEntries([...e.features, ...listed, ...e.releases].filter((s) => s.spec).map((s) => [s.spec, s.lane]));
  const stories = listed.filter((s) => s.level !== "release" && !s.dropped);
  const features = e.features.filter((f) => !f.dropped);
  const releases = new Set([...e.releases, ...listed.filter((s) => s.level === "release")].map((s) => s.spec)).size;
  const byDue = [...listed, ...e.releases].filter((s) => !s.done).flatMap((s) => s.milestones).filter((m) => m.due).sort((x, y) => x.due.localeCompare(y.due))[0];
  const doneFeatures = features.filter((f) => f.done).length;
  return html`<div class="page" data-test="epic-view"><${Page} crumbs=${crumbs} title=${e.title}
      badges=${html`<${Tag} tone="dark" data-test="epic-level">${(LEVEL_WORD[e.level] || "Épico").toUpperCase()}${e.position ? ` · ${String(e.position).padStart(2, "0")}` : ""}<//>
        <${Pill} tone=${tone} class=${`pill tone-${tone} wrap`} data-test="epic-health" data-health=${e.health.key}>${health} · ${e.health.reason}<//>
        ${e.tags.map((t) => html`<${Tag}>${t}<//>`)}${e.team ? html`<${Tag} tone="dark">${e.team} lidera<//>` : null}
        ${e.teams.filter((t) => !t.lead).map((t) => html`<${Tag} tone="outline">${t.name}<//>`)}`}
      lead=${[e.assignee ? `Responsável ${e.assignee}` : "", plural(features.length, "feature", "features"), plural(stories.length, "story", "stories"), releases ? plural(releases, "release", "releases") : "", e.created ? `criado em ${shortDate(e.created)}` : "", "aberto a novas features e stories"].filter(Boolean).join(" · ")}
      actions=${html`<a class="btn" href="#/portfolio/gantt">Abrir no Gantt</a>${adds ? html`<button type="button" class="btn" onClick=${() => setAsk({ kind: "feature", parent: e.id })}>Nova feature</button>
          <button type="button" class="btn" onClick=${() => setAsk({ kind: "story", parent: e.id, title: e.title })}>Nova story</button>` : null}
        ${e.command ? html`<button type="button" class="btn primary" onClick=${() => setRunning(true)}>Executar o que está pronto</button>` : null}`}>
    <${Stale} resource=${epic} />
    ${e.writable ? html`<${RoleNote} data=${e} writes=${[["tarefas/child-new", "criar feature ou story"]]} />` : null}
    <${Notice} notice=${notice} onClose=${() => setNotice(null)} />
    <div class="kpis" data-test="progress">
      <${Kpi} label="Stories concluídas" value=${`${stories.filter((s) => s.done).length} de ${stories.length}`} bar=${parts(stories)}
        text=${unreadCount(stories) ? plural(unreadCount(stories), "não lida", "não lidas") : ""} />
      ${features.length ? html`<${Kpi} label="Features" value=${`${doneFeatures} de ${features.length}`} text=${doneFeatures === features.length ? "todas concluídas" : ["build", "review", "design", "triage", "blocked"].map((step) => [step, features.filter((f) => !f.done && f.lane === step).length])
        .filter(([, n]) => n).map(([step, n]) => `${n} em ${STEP_WORD[step].toLowerCase()}`).join(" · ")} />` : null}
      ${byDue ? html`<${Kpi} label="Próximo marco" value=${dayMonth(byDue.due)} text=${`${byDue.name}${daysLeft(byDue.due)}`} href="#/portfolio/marcos" />` : null}
      <div class=${"kpi" + (e.waiting.length ? " kpi-marked" : "")}><span class="kpi-label">Esperando você</span>
        <span class="kpi-value">${plural(e.waiting.length, "decisão", "decisões")}</span>
        <span class="kpi-text">${e.waiting.length ? e.waiting.slice(0, 3).map((w) => `#${w.spec} ${w.label}`).join(", ") : "nada espera por você"}</span></div>
    </div>
    <${EffortTotals} path=${read("effort-epic", { id: e.id })} tick=${tick} />
    <div class="columns-2">
      <div class="wide stack">
        ${e.objective || e.done_when ? html`<${Card}><div class="split">
          ${e.objective ? html`<div><h2>Objetivo</h2><${Markdown} text=${e.objective} /></div>` : null}
          ${e.done_when ? html`<div><h2>Pronto quando</h2>${e.criteria.length
            ? html`<ul class="ready-when">${e.criteria.map((c) => html`<li><span aria-label=${c.done ? "feito" : "em aberto"}>${c.done ? "✓" : "○"}</span>${inline(c.text)}</li>`)}</ul>`
            : html`<${Markdown} text=${e.done_when} />`}</div>` : null}</div><//>` : null}
        <${Teams} teams=${e.teams} />
        <${Malformed} lines=${e.malformedTasks} />
        <section class="card card-flush" aria-label="Features e stories" data-test="members">
          <div class="waves-head"><h2>Features e stories</h2><span class="note">clique numa feature para ver o detalhe ao lado, e na seta de uma spec para ver do que ela depende e o que libera · as etiquetas mostram o marco que cada story atende</span>
            <span class="end"><button type="button" class="btn btn-small" onClick=${() => setClosed([])}>Expandir tudo</button>
              <button type="button" class="btn btn-small" onClick=${() => setClosed(groups.map((g) => g.id))}>Recolher tudo</button></span></div>
          <div class="scroll-x"><div class="member-list">${groups.map((g) => html`<${Feature} key=${g.id} ...${g} steps=${steps} open=${!closed.includes(g.id)} selected=${Boolean(g.feature && picked && picked.spec === g.id)}
            onPick=${() => g.feature && setChosen(g.id)}
            onAdd=${adds ? () => setAsk(g.feature ? { kind: "story", parent: g.id, title: g.title } : { kind: "story", parent: e.id, title: e.title }) : null} onToggle=${() => setClosed(closed.includes(g.id) ? closed.filter((c) => c !== g.id) : [...closed, g.id])} />`)}
            ${e.releases.length ? html`<div class="wave" data-releases><${LevelTag} level="release" /><span class="note">não contam como story nem feature</span></div>
              ${e.releases.map((r) => html`<${Member} m=${r} steps=${steps} key=${r.label} />`)}` : null}</div></div>
        </section>
        ${e.edges.length ? html`<${Card} title="Dependências" note=${e.critical_path.length ? `caminho crítico ${e.critical_path.join(" → ")}` : ""}><${EpicGraph} epic=${{ ...e, groups: waves }} /><//>` : null}
      </div>
      <aside class="narrow stack">${picked ? html`<${FeatureDetail} feature=${picked} steps=${steps} number=${e.features.indexOf(picked) + 1} />` : null}
        <p class="note"><a href=${viewHref("spec:" + e.id)}>Abrir a spec do épico</a></p>
        <code class="command" data-test="view-cli">${e.cli}</code></aside>
    </div>
    ${ask ? html`<${NewChild} ask=${ask} epic=${e} onClose=${() => setAsk(null)} onDone=${(n) => { setNotice(n); epic.reload(); }} />` : null}
    ${running ? html`<${Dialog} title="Executar o que está pronto" onClose=${() => setRunning(false)} test="run">
      <p>Copie o comando e rode no agente; o portal não inicia processo.</p><code class="command">${e.command}</code>
      <div class="dialog-actions"><button type="button" class="btn primary" onClick=${() => setRunning(false)}>Fechar</button></div><//>` : null}<//></div>`;
}
