// A vista de um épico: selos, título, os números dele, o objetivo e o critério de pronto nas palavras da própria spec,
// as features que abrem as stories, o detalhe da feature escolhida ao lado e o grafo das dependências por onda.
import {
  html, useState, useResource, ResourceView, Page, Card, Kpi, Pill, Tag, TypeTag, LevelTag, MilestoneChip, Dialog, Progress, SegBar, StepPill, STEP_WORD,
  ago, plural, shortDate, dayMonth, waveName, EffortTotals,
} from "/static/js/kit.js";
import { Markdown, inline } from "/static/screens/tarefas/markdown.js";
import { read, write, viewHref, Notice, Malformed, LEVEL_WORD } from "/static/screens/tarefas/detail.js";

const NODE = { w: 210, h: 58, gx: 70, gy: 18, top: 34 };
const clip = (text, n) => (text.length > n ? text.slice(0, n - 1) + "…" : text);
const PART = { triage: "design", design: "design", build: "build", review: "build", done: "done", blocked: "blocked", unread: "unknown" };
const parts = (members) => ["done", "build", "design", "blocked", "unknown"].map((name) => [name, members.filter((m) => (PART[m.lane] || "design") === name).length]);
const ORDER = ["blocked", "build", "review", "unread", "design", "triage", "done"];
const unreadCount = (members) => members.filter((m) => m.lane === "unread").length;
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
      const state = m.waiting_on.length ? "■ espera " + m.waiting_on.join(", ") : m.done ? "✓ concluída" : m.dropped ? "abandonada" : STEP_WORD[m.lane] || "Sem spec";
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

function Member({ m, plain }) {
  return html`<div class="member" data-member=${m.label}>
    <span><span class="marco-id"><code>${m.spec || m.label}</code>${m.level === "release" ? html`<${LevelTag} level="release" />` : null}<${TypeTag} id=${m.type_id} name=${m.type} /></span>${m.spec ? html`<a href=${viewHref("spec:" + m.spec)}>${m.title}</a>` : html`<strong>${m.title}</strong>`}
      ${(m.milestones || []).length ? html`<span class="card-marcos">${m.milestones.map((x) => html`<${MilestoneChip} milestone=${x} />`)}</span>` : null}</span>
    <span data-test="member-state">${m.dropped ? html`<${Tag} tone="outline">Abandonada<//>` : html`<${StepPill} step=${m.lane} />`}</span>
    <span class="note">${m.team ? html`<strong>${m.team}</strong><br />` : null}${m.assignee || (m.done || m.dropped || m.lane === "unread" ? "" : "Sem responsável")}</span>
    <span>${m.tasks ? html`<${Progress} ...${m.tasks} tone=${m.lane === "blocked" ? "blocked" : m.done ? "done" : "build"} unit="tasks" />` : m.done ? html`<${SegBar} parts=${[["done", 1]]} thin label="concluída" />` : null}</span>
    <span class="age">${ago(m.age_days)}</span></div>`;
}

const daysLeft = (iso) => {
  const n = Math.round((Date.parse(iso) - Date.parse(new Date().toISOString().slice(0, 10))) / 86_400_000);
  return n > 0 ? ` · faltam ${plural(n, "dia", "dias")}` : "";
};
const range = (a, b) => (a ? (a === b ? dayMonth(a) : `${dayMonth(a)} a ${dayMonth(b)}`) : "");

// Uma feature (ou o grupo das stories sem feature) que abre as suas stories.
function Feature({ id, kicker, title, lane, stories, team, dates, open, selected, onToggle, onPick, onAdd }) {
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
    ${open ? stories.map((s) => html`<${Member} m=${s} key=${s.label} />`) : null}`;
}

function FeatureDetail({ feature, number }) {
  return html`<${Card} data-test="feature-detail"><div class="stack">
    <div><span class="kicker">FEATURE ${String(number).padStart(2, "0")} · ${feature.dropped ? "Abandonada" : STEP_WORD[feature.lane] || "Sem etapa"}</span><h2>${feature.title}</h2>
      <span class="note">${[feature.team, feature.assignee, range(feature.start, feature.end)].filter(Boolean).join(" · ")}</span></div>
    ${feature.about ? html`<${Markdown} text=${feature.about} />` : null}
    ${feature.criteria.length || feature.criteria_text ? html`<div><h3>Critérios de aceite</h3>${feature.criteria.length
      ? html`<ul class="criteria">${feature.criteria.map((c) => html`<li><input type="checkbox" checked=${c.done} disabled aria-label=${c.done ? "feito" : "em aberto"} />${inline(c.text)}</li>`)}</ul>`
      : html`<${Markdown} text=${feature.criteria_text} />`}</div>` : null}
    ${feature.depends_on.length ? html`<div><h3>Depende de</h3><p>${feature.depends_on.map((d, i) => html`${i ? " · " : ""}<a href=${viewHref("spec:" + d.id)}>${d.title}</a>`)}</p></div>` : null}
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
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [written, setWritten] = useState(false);   // parte já gravada: reenviar criaria outra
  const set = (name) => (event) => setValues({ ...values, [name]: event.target.value });
  const save = async (event) => {
    event.preventDefault();
    setBusy(true);
    try {
      const made = await write("child-new", { parent: ask.parent, kind: ask.kind, ...values });
      onDone({ kind: "ok", text: `Criada a #${made.spec}.`, href: viewHref("spec:" + made.spec) });
      onClose();
    } catch (e) {
      setError(e.message);
      setWritten(Boolean(e.body && e.body.created));
      setBusy(false);
    }
  };
  const ready = values.title.trim() && values.problem.trim() && (!feature || values.story.trim());
  return html`<${Dialog} title=${feature ? "Nova feature" : "Nova story"} onClose=${onClose} test="child-new"><form class="form" onSubmit=${save}>
    <p class="note">${feature ? `No épico ${epic.title}. Uma feature é a spec que lista stories, então ela nasce com a primeira.` : `Em ${ask.title}.`}</p>
    <label>Título<input type="text" value=${values.title} onInput=${set("title")} required /></label>
    ${feature ? html`<label>Primeira story<input type="text" value=${values.story} onInput=${set("story")} required /></label>` : null}
    <label>Problema<textarea rows="4" value=${values.problem} onInput=${set("problem")} required></textarea></label>
    ${epic.subjects.length ? html`<label>Assunto<select value=${values.subject} onChange=${set("subject")}><option value="">Padrão do store</option>
      ${epic.subjects.map((s) => html`<option value=${s.id}>${s.name}</option>`)}</select></label>` : null}
    ${error ? html`<p class="notice notice-error" role="alert">${error}</p>` : null}
    <div class="dialog-actions"><button type="button" class="btn" onClick=${onClose}>Cancelar</button>
      <button type="submit" class="btn primary" disabled=${busy || written || !ready}>Criar</button></div></form><//>`;
}

const EPIC_HEALTH = (e) => (e.members.some((m) => m.lane === "blocked") ? ["Em risco", "attention"] : null);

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
  const health = EPIC_HEALTH(e);
  const groups = [...e.features.map((f, n) => ({ id: f.spec, kicker: `FEATURE ${String(n + 1).padStart(2, "0")}`, title: f.title, lane: f.lane, stories: f.stories, team: f.team, dates: range(f.start, f.end), feature: f })),
    ...(e.loose_stories.length ? [{ id: "none", kicker: "SEM FEATURE", title: "Stories soltas do épico", lane: stepOf(e.loose_stories.filter((s) => !s.dropped)), stories: e.loose_stories, team: "", dates: "" }] : [])];
  const picked = e.features.find((f) => f.spec === chosen) || e.features.find((f) => f.lane !== "done" && !f.dropped) || e.features[0];
  const listed = groups.flatMap((g) => g.stories);
  const stories = listed.filter((s) => s.level !== "release" && !s.dropped);
  const features = e.features.filter((f) => !f.dropped);
  const releases = new Set([...e.releases, ...listed.filter((s) => s.level === "release")].map((s) => s.spec)).size;
  const byDue = [...listed, ...e.releases].filter((s) => !s.done).flatMap((s) => s.milestones).filter((m) => m.due).sort((x, y) => x.due.localeCompare(y.due))[0];
  const doneFeatures = features.filter((f) => f.done).length;
  return html`<div class="page" data-test="epic-view"><${Page} crumbs=${crumbs} title=${e.title}
      badges=${html`<${Tag} tone="dark" data-test="epic-level">${(LEVEL_WORD[e.level] || "Épico").toUpperCase()}${e.position ? ` · ${String(e.position).padStart(2, "0")}` : ""}<//>
        ${health ? html`<${Pill} tone=${health[1]}>${health[0]}<//>` : null}
        ${e.tags.map((t) => html`<${Tag}>${t}<//>`)}${e.team ? html`<${Tag} tone="dark">${e.team} lidera<//>` : null}
        ${e.teams.filter((t) => !t.lead).map((t) => html`<${Tag} tone="outline">${t.name}<//>`)}`}
      lead=${[e.assignee ? `Responsável ${e.assignee}` : "", plural(features.length, "feature", "features"), plural(stories.length, "story", "stories"), releases ? plural(releases, "release", "releases") : "", e.created ? `criado em ${shortDate(e.created)}` : "", "aberto a novas features e stories"].filter(Boolean).join(" · ")}
      actions=${html`<a class="btn" href="#/portfolio/gantt">Abrir no Gantt</a>${e.writable ? html`<button type="button" class="btn" onClick=${() => setAsk({ kind: "feature", parent: e.id })}>Nova feature</button>
          <button type="button" class="btn" onClick=${() => setAsk({ kind: "story", parent: e.id, title: e.title })}>Nova story</button>` : null}
        ${e.command ? html`<button type="button" class="btn primary" onClick=${() => setRunning(true)}>Executar o que está pronto</button>` : null}`}>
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
          <div class="waves-head"><h2>Features e stories</h2><span class="note">clique numa feature para ver o detalhe ao lado · as etiquetas mostram o marco que cada story atende</span>
            <span class="end"><button type="button" class="btn btn-small" onClick=${() => setClosed([])}>Expandir tudo</button>
              <button type="button" class="btn btn-small" onClick=${() => setClosed(groups.map((g) => g.id))}>Recolher tudo</button></span></div>
          <div class="scroll-x"><div class="member-list">${groups.map((g) => html`<${Feature} key=${g.id} ...${g} open=${!closed.includes(g.id)} selected=${Boolean(g.feature && picked && picked.spec === g.id)}
            onPick=${() => g.feature && setChosen(g.id)}
            onAdd=${e.writable ? () => setAsk(g.feature ? { kind: "story", parent: g.id, title: g.title } : { kind: "story", parent: e.id, title: e.title }) : null} onToggle=${() => setClosed(closed.includes(g.id) ? closed.filter((c) => c !== g.id) : [...closed, g.id])} />`)}
            ${e.releases.length ? html`<div class="wave" data-releases><${LevelTag} level="release" /><span class="note">não contam como story nem feature</span></div>
              ${e.releases.map((r) => html`<${Member} m=${r} key=${r.label} />`)}` : null}</div></div>
        </section>
        ${e.edges.length ? html`<${Card} title="Dependências" note=${e.critical_path.length ? `caminho crítico ${e.critical_path.join(" → ")}` : ""}><${EpicGraph} epic=${{ ...e, groups: waves }} /><//>` : null}
      </div>
      <aside class="narrow stack">${picked ? html`<${FeatureDetail} feature=${picked} number=${e.features.indexOf(picked) + 1} />` : null}
        <p class="note"><a href=${viewHref("spec:" + e.id)}>Abrir a spec do épico</a></p>
        <code class="command" data-test="view-cli">${e.cli}</code></aside>
    </div>
    ${ask ? html`<${NewChild} ask=${ask} epic=${e} onClose=${() => setAsk(null)} onDone=${(n) => { setNotice(n); epic.reload(); }} />` : null}
    ${running ? html`<${Dialog} title="Executar o que está pronto" onClose=${() => setRunning(false)} test="run">
      <p>Copie o comando e rode no agente; o portal não inicia processo.</p><code class="command">${e.command}</code>
      <div class="dialog-actions"><button type="button" class="btn primary" onClick=${() => setRunning(false)}>Fechar</button></div><//>` : null}<//></div>`;
}
