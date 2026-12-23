// A vista de um épico: selos, título, os números dele, o objetivo e o critério de pronto nas palavras da própria spec,
// as ondas que abrem nas specs, o detalhe da onda escolhida ao lado e o grafo das dependências.
import {
  html, useState, useResource, ResourceView, Page, Card, Kpi, Pill, Tag, Progress, SegBar, StepPill, STEP_WORD, ago, plural, shortDate, waveName,
} from "/static/js/kit.js";
import { Markdown } from "/static/screens/tarefas/markdown.js";
import { read, viewHref, Malformed, LEVEL_WORD } from "/static/screens/tarefas/detail.js";

const NODE = { w: 210, h: 58, gx: 70, gy: 18, top: 34 };
const clip = (text, n) => (text.length > n ? text.slice(0, n - 1) + "…" : text);
const PART = { triage: "design", design: "design", build: "build", review: "build", done: "done", blocked: "blocked" };
const parts = (members) => ["done", "build", "design", "blocked"].map((name) => [name, members.filter((m) => (PART[m.lane] || "design") === name).length]);
const ORDER = ["blocked", "build", "review", "design", "triage", "done"];
const stepOf = (members) => ORDER.find((step) => members.some((m) => (m.lane || "triage") === step)) || "triage";

// Membros numa grade (coluna = onda, linha = ordem na onda) com cada aresta "after" desenhada como um path.
function EpicGraph({ epic }) {
  const place = {};
  epic.groups.forEach((group, col) => {
    epic.members.filter((m) => (m.group || 0) === group.wave).forEach((m, row) => {
      place[m.label] = { x: col * (NODE.w + NODE.gx) + 8, y: NODE.top + row * (NODE.h + NODE.gy) };
    });
  });
  const spots = Object.values(place);
  const width = Math.max(0, ...spots.map((p) => p.x)) + NODE.w + 8;
  const height = Math.max(NODE.top, ...spots.map((p) => p.y)) + NODE.h + 8;
  const critical = new Set(epic.critical_path);
  return html`<div class="scroll-x"><svg class="epic-graph" data-test="epic-graph" viewBox=${`0 0 ${width} ${height}`} width=${width} height=${height}
      role="img" aria-label=${`Grafo de dependências da spec ${epic.id}`}>
    <defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
      <path d="M0,0 L10,5 L0,10 z" class="edge-head" /></marker></defs>
    ${epic.groups.map((g, i) => html`<text class="wave-title" x=${i * (NODE.w + NODE.gx) + 8} y="18">${clip(waveName(g), 32)}</text>`)}
    ${epic.edges.filter((e) => place[e.from] && place[e.to]).map((e) => {
      const a = place[e.from], b = place[e.to];
      const x1 = a.x + NODE.w, y1 = a.y + NODE.h / 2, x2 = b.x, y2 = b.y + NODE.h / 2;
      const mid = (x1 + x2) / 2;
      const hot = critical.has(e.from) && critical.has(e.to);
      return html`<path class=${"edge" + (hot ? " critical" : "")} data-edge=${`${e.from}->${e.to}`} marker-end="url(#arrow)"
        d=${`M${x1},${y1} C${mid},${y1} ${mid},${y2} ${x2 - 2},${y2}`} />`;
    })}
    ${epic.members.filter((m) => place[m.label]).map((m) => {
      const p = place[m.label];
      const state = m.waiting_on.length ? "■ espera " + m.waiting_on.join(", ") : m.done ? "✓ concluída" : STEP_WORD[m.lane] || "Sem spec";
      const box = html`<g class=${"node" + (m.lane === "blocked" ? " blocked" : "") + (m.done ? " done" : "") + (critical.has(m.label) ? " critical" : "")}
          data-member=${m.label}><title>${m.title}</title>
        <rect x=${p.x} y=${p.y} width=${NODE.w} height=${NODE.h} rx="8" />
        <text x=${p.x + 10} y=${p.y + 20} class="node-label">${m.label}${m.spec ? ` · #${m.spec}` : ""}</text>
        <text x=${p.x + 10} y=${p.y + 36} class="node-title">${clip(m.title, 28)}</text>
        <text x=${p.x + 10} y=${p.y + 51} class="node-stage">${clip(state, 30)}</text>
      </g>`;
      return m.spec ? html`<a href=${viewHref("spec:" + m.spec)}>${box}</a>` : box;
    })}
  </svg></div>`;
}

function Member({ m }) {
  return html`<div class="member" data-member=${m.label}>
    <span><code>${m.spec || m.label}</code><br />${m.spec ? html`<a href=${viewHref("spec:" + m.spec)}>${m.title}</a>` : html`<strong>${m.title}</strong>`}</span>
    <span data-test="member-state"><${StepPill} step=${m.lane} /></span>
    <span class="note">${m.team ? html`<strong>${m.team}</strong><br />` : null}${m.assignee || (m.done ? "" : "Sem responsável")}</span>
    <span>${m.tasks ? html`<${Progress} ...${m.tasks} tone=${m.lane === "blocked" ? "blocked" : "build"} unit="tasks" />` : m.done ? html`<${SegBar} parts=${[["done", 1]]} thin label="concluída" />` : null}</span>
    <span class="age">${ago(m.age_days)}</span></div>`;
}

function Wave({ wave, open, selected, onToggle, onPick }) {
  const done = wave.members.filter((m) => m.done).length;
  return html`<div class=${"wave" + (selected ? " selected" : "")} data-wave=${wave.wave}>
      <button type="button" class="fold" aria-expanded=${open} aria-label=${`${open ? "Recolher" : "Abrir"} ${wave.title}`} onClick=${onToggle}>${open ? "▾" : "▸"}</button>
      <button type="button" class="wave-pick" aria-pressed=${selected} onClick=${onPick}>
        <span><span class="kicker">${wave.wave ? `ONDA ${String(wave.wave).padStart(2, "0")}` : "SEM ONDA"}</span><strong>${wave.title}</strong></span>
        <${StepPill} step=${stepOf(wave.members)} />
        <span><${SegBar} parts=${parts(wave.members)} thin /><span class="sub">${done} de ${plural(wave.members.length, "spec", "specs")}</span></span>
        <span class="sub">${wave.due ? `até ${shortDate(wave.due)}` : ""}</span></button></div>
    ${open ? wave.members.map((m) => html`<${Member} m=${m} key=${m.label} />`) : null}`;
}

function Selected({ wave, epic }) {
  const labels = new Set(wave.members.map((m) => m.label));
  const outside = [...new Set(wave.members.flatMap((m) => m.after))].filter((label) => !labels.has(label))
    .map((label) => epic.members.find((m) => m.label === label)).filter(Boolean);
  const waits = epic.waiting.filter((w) => wave.members.some((m) => m.spec === w.spec));
  const people = [...new Set(wave.members.map((m) => m.assignee).filter(Boolean))];
  return html`<${Card} data-test="wave-detail"><div class="stack">
    <div><span class="kicker">${wave.wave ? `ONDA ${String(wave.wave).padStart(2, "0")}` : "SEM ONDA"} · ${STEP_WORD[stepOf(wave.members)]}</span><h2>${wave.title}</h2>
      <span class="note">${[plural(wave.members.length, "spec", "specs"), people.join(", "), wave.due ? `até ${shortDate(wave.due)}` : ""].filter(Boolean).join(" · ")}</span></div>
    <div><h3>Depende de</h3>${outside.length ? html`<ul class="rows">${outside.map((m) => html`<li><code>${m.label}</code>${m.spec ? html`<a href=${viewHref("spec:" + m.spec)}>${m.title}</a>`
      : html`<span class="grow">${m.title}</span>`}<${StepPill} step=${m.lane} /></li>`)}</ul>` : html`<p class="note">Nenhuma spec de outra onda.</p>`}</div>
    ${waits.map((w) => html`<div class="decision"><div class="decision-text"><strong>${w.title}</strong><p>#${w.spec} · ${w.reason}</p></div>
      <a class="btn btn-small btn-accent" href=${viewHref("spec:" + w.spec)}>Abrir a spec para decidir</a></div>`)}
    <p class="note"><a href="#/portfolio/gantt">Ver no Gantt</a></p></div><//>`;
}

const EPIC_HEALTH = (e) => (e.members.some((m) => m.lane === "blocked") ? ["Em risco", "attention"] : null);

export function EpicView({ id, tick }) {
  const [closed, setClosed] = useState([]);
  const [chosen, setChosen] = useState(null);
  const epic = useResource(read("epic", { id }), tick);
  const e = epic.data;
  const crumbs = [{ text: "Specs" }, { text: "Portfólio", href: "#/portfolio" }, { text: e ? e.title : `Épico ${id}` }];
  if (!e) return html`<${Page} crumbs=${crumbs}><${ResourceView} resource=${epic} /><//>`;
  const waves = e.groups.map((g) => {
    const members = e.members.filter((m) => (m.group || 0) === g.wave);
    return { ...g, members, due: members.map((m) => m.due).filter(Boolean).sort().pop() || "" };
  });
  const isDone = (w) => w.members.length > 0 && w.members.every((m) => m.done);
  const current = waves.find((w) => w.wave === chosen) || waves.find((w) => !isDone(w)) || waves[0];
  const states = parts(e.members);
  const health = EPIC_HEALTH(e);
  const next = e.members.filter((m) => m.due && !m.done).sort((a, b) => a.due.localeCompare(b.due))[0];
  const goal = e.due ? { due: e.due, text: "prazo do épico" } : next ? { due: next.due, text: next.title } : null;
  const doneWaves = waves.filter(isDone).length;
  return html`<div class="page" data-test="epic-view"><${Page} crumbs=${crumbs} title=${e.title}
      badges=${html`<${Tag} tone="dark" data-test="epic-level">${(LEVEL_WORD[e.level] || "Épico").toUpperCase()}${e.position ? ` · ${String(e.position).padStart(2, "0")}` : ""}<//>
        ${health ? html`<${Pill} tone=${health[1]}>${health[0]}<//>` : null}
        ${e.tags.map((t) => html`<${Tag}>${t}<//>`)}${e.team ? html`<${Tag} tone="outline">${e.team}<//>` : null}`}
      lead=${[e.assignee ? `Responsável ${e.assignee}` : "", plural(waves.length, "onda", "ondas"), plural(e.members.length, "spec", "specs"), e.created ? `criado em ${shortDate(e.created)}` : ""].filter(Boolean).join(" · ")}
      actions=${html`<a class="btn" href="#/portfolio/gantt">Abrir no Gantt</a><a class="btn" href=${viewHref("spec:" + e.id)}>Abrir a spec do épico</a>`}>
    <div class="kpis" data-test="progress">
      <${Kpi} label="Specs concluídas" value=${`${e.progress.done} de ${e.progress.total}`} bar=${states} />
      <${Kpi} label="Ondas" value=${`${doneWaves} de ${waves.length}`} text=${doneWaves === waves.length ? "todas concluídas" : `${waves.length - doneWaves} em aberto`} />
      ${goal ? html`<${Kpi} label="Próxima meta" value=${shortDate(goal.due)} text=${goal.text} />` : null}
      <div class=${"kpi" + (e.waiting.length ? " kpi-marked" : "")}><span class="kpi-label">Esperando você</span>
        <span class="kpi-value">${plural(e.waiting.length, "decisão", "decisões")}</span>
        <span class="kpi-text">${e.waiting.length ? e.waiting.slice(0, 3).map((w) => "#" + w.spec).join(", ") : "nada espera por você"}</span></div>
    </div>
    <div class="columns-2">
      <div class="wide stack">
        ${e.objective || e.done_when ? html`<${Card}><div class="split">
          ${e.objective ? html`<div><h2>Objetivo</h2><${Markdown} text=${e.objective} /></div>` : null}
          ${e.done_when ? html`<div><h2>Pronto quando</h2><${Markdown} text=${e.done_when} /></div>` : null}</div><//>` : null}
        <${Malformed} lines=${e.malformedTasks} />
        <section class="card card-flush" aria-label="Ondas e specs" data-test="members">
          <div class="waves-head"><h2>Ondas e specs</h2><span class="note">clique numa onda para ver o detalhe ao lado</span>
            <span class="end"><button type="button" class="btn btn-small" onClick=${() => setClosed([])}>Expandir tudo</button>
              <button type="button" class="btn btn-small" onClick=${() => setClosed(waves.map((w) => w.wave))}>Recolher tudo</button></span></div>
          <div class="scroll-x"><div class="member-list">${waves.map((w) => html`<${Wave} key=${w.wave} wave=${w} open=${!closed.includes(w.wave)} selected=${current && current.wave === w.wave}
            onPick=${() => setChosen(w.wave)} onToggle=${() => setClosed(closed.includes(w.wave) ? closed.filter((c) => c !== w.wave) : [...closed, w.wave])} />`)}</div></div>
        </section>
        ${e.edges.length ? html`<${Card} title="Dependências" note=${e.critical_path.length ? `caminho crítico ${e.critical_path.join(" → ")}` : ""}><${EpicGraph} epic=${{ ...e, groups: waves }} /><//>` : null}
      </div>
      <aside class="narrow stack">${current ? html`<${Selected} wave=${current} epic=${e} />` : null}
        <code class="command" data-test="view-cli">${e.cli}</code></aside>
    </div><//></div>`;
}
