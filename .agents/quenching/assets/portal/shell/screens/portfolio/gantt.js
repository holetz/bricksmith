// O Gantt: linhas por marco, épico, time ou carga, em semanas ou meses, com a coluna de nomes fixa à esquerda, a marca
// de hoje e um losango na data de cada marco. Os escopos e as contagens dos marcos vêm do painel (o mesmo verbo da tela
// Marcos); as barras vão das datas da própria spec, nunca derivadas aqui. Arrastar barra não existe: datas não mudam
// por esta tela. A situação vai também no texto da linha, então a cor nunca a carrega sozinha.
import {
  html, useState, useResource, ResourceView, Page, Card, Kpi, Segmented, Select, TypeTag, plural, shortDate, dayMonth,
} from "/static/js/kit.js";
import { BASE, specHref } from "/static/screens/portfolio/common.js";

const DAY = 86_400_000;
const PER_DAY = { week: 46 / 7, month: 22 / 7 };
// A coluna de nomes; numa tela estreita ela encolhe (o mesmo corte do `portal.css`).
const LEFT = globalThis.matchMedia?.("(max-width: 600px)").matches ? 190 : 320;
const SOON = 28;
const MONTH = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"];
export const STATE = { done: "Concluída", build: "Execução e revisão", design: "Desenho e triagem", blocked: "Bloqueada", dropped: "Abandonada" };
const FILL = { done: "ok", build: "running", design: "", blocked: "critical", dropped: "" };
const MODES = [["marcos", "Marcos"], ["epicos", "Épicos"], ["times", "Times"], ["carga", "Carga"]];
const parse = (iso) => Date.parse(iso + "T00:00:00Z");
const iso = (ms) => new Date(ms).toISOString().slice(0, 10);
const monday = (ms) => ms - ((new Date(ms).getUTCDay() + 6) % 7) * DAY;

// A escala: do início da semana da primeira data a pelo menos oito semanas depois de hoje.
export function scale(dates, today, zoom) {
  const times = dates.map(parse);
  const from = monday(Math.min(...times, parse(today)) - 7 * DAY);
  const to = Math.max(...times.map((t) => t + 14 * DAY), parse(today) + 56 * DAY);
  const perDay = PER_DAY[zoom] || PER_DAY.week;
  const months = [], weeks = [];
  for (let t = from; t <= to; t += DAY) {
    const day = new Date(t);
    if (t === from || day.getUTCDate() === 1) months.push(t);
    if (day.getUTCDay() === 1) weeks.push(t);
  }
  if (months.length > 1 && ((months[1] - months[0]) / DAY) * perDay < 60) months.shift(); // o nome não cabe
  return { x: (ms) => ((ms - from) / DAY) * perDay, width: ((to - from) / DAY) * perDay, months, weeks };
}

const percent = (tasks) => (tasks && tasks.total ? Math.round((tasks.done / tasks.total) * 100) : null);
const span = (items) => {
  const dated = items.filter((i) => i.start);
  return dated.length ? { start: dated.map((i) => i.start).sort()[0], end: dated.map((i) => i.end).sort().pop() } : null;
};
const stateOf = (items) => ["blocked", "build", "design", "done"].find((s) => items.some((i) => i.state === s)) || "design";

// ---- linhas por modo --------------------------------------------------------------------------------------------

// Cada grupo: {key, date, title, sub, bar: {start, end, share}, due, tone, rows}
function groupsOf(data, mode, filters) {
  const items = data.items;
  const keep = (i) => (!filters.kind || i.type_id === filters.kind) && (!filters.team || i.team_id === filters.team)
    && (!filters.missing || mode !== "marcos" || i.state !== "done");
  if (mode === "marcos") {
    return data.milestones.map((m) => {
      const rows = m.stories.map((id) => items[id]).filter((i) => i && keep(i))
        .sort((a, b) => (a.start || "9999").localeCompare(b.start || "9999"));
      const all = span(m.stories.map((id) => items[id]).filter(Boolean));
      const t = m.totals;
      return {
        key: m.id, date: dayMonth(m.due), title: m.name, due: m.due, tone: m.situation && m.situation.tone,
        sub: !t.total ? "sem specs" : t.remaining ? [`faltam ${t.remaining} de ${plural(t.total, "story", "stories")}`, m.situation ? m.situation.word.toLowerCase() : ""].filter(Boolean).join(" · ")
          : `entregue · ${plural(t.total, "story", "stories")}`,
        bar: all && { start: all.start, end: m.due && m.due > all.start ? m.due : all.end, share: t.total ? t.done / t.total : 0 },
        rows: rows.map((i) => ({ item: i, sub: [i.type, i.person, m.stories.length && alsoText(data, i.id, m.id)].filter(Boolean).join(" · ") })),
      };
    });
  }
  // Épicos e times mostram features; uma story fora de feature entra como ela mesma.
  const features = new Map();
  Object.values(items).forEach((i) => { if (i.level === "feature") features.set(i.id, []); });
  Object.values(items).forEach((i) => i.features.forEach((f) => features.has(f) && features.get(f).push(i)));
  const featureRow = (id) => {
    const f = items[id], own = f.state === "dropped" ? [] : features.get(id) || [];
    const range = span([...own, f]);
    const kept = own.filter((s) => s.state !== "dropped");
    const work = kept.filter((s) => s.level !== "release");
    const done = work.filter((s) => s.state === "done").length;
    const state = f.state === "dropped" ? f.state : kept.length ? stateOf(kept) : f.state;
    return { item: { ...f, start: range && range.start, end: range && range.end, state,
      tasks: work.length ? { done, total: work.length } : f.tasks }, sub: ["Feature", STATE[state], f.team, f.person].filter(Boolean).join(" · "), say: true };
  };
  const storyRow = (i) => ({ item: i, sub: [i.level === "release" ? "Release" : "Story", i.type, STATE[i.state], i.team, i.person].filter(Boolean).join(" · "), say: true });
  const rowsOf = (members) => members.filter((i) => i && i.level !== "epic" && keep(i))
    .filter((i) => i.level === "feature" || !i.features.some((f) => members.some((m) => m && m.id === f && m.state !== "dropped")))
    .sort((a, b) => (b.level === "feature") - (a.level === "feature"))
    .map((i) => (i.level === "feature" ? featureRow(i.id) : storyRow(i)));
  const groupBar = (rows) => {
    const range = span(rows.map((r) => r.item));
    const work = rows.filter((r) => r.item.level !== "release" && r.item.state !== "dropped");
    const done = work.filter((r) => r.item.state === "done").length;
    return range && { ...range, share: work.length ? done / work.length : 0 };
  };
  if (mode === "epicos") {
    const byEpic = data.epics.map((e, n) => {
      const listed = Object.values(items).filter((i) => i.epics.includes(e.id));
      // Uma feature abandonada sai das contas; as stories dela entram no épico como linhas próprias.
      const gone = listed.filter((i) => i.level === "feature" && i.state === "dropped").map((i) => i.id);
      const members = [...listed, ...Object.values(items).filter((i) => !listed.includes(i) && i.features.some((f) => gone.includes(f)))];
      const rows = rowsOf(members);
      const kept = rows.filter((r) => r.item.state !== "dropped");
      const features = kept.filter((r) => r.item.level === "feature").length;
      const releases = kept.filter((r) => r.item.level === "release").length, stories = kept.length - features - releases;
      const counts = [features ? plural(features, "feature", "features") : "", stories ? plural(stories, "story", "stories") : "", releases ? plural(releases, "release", "releases") : ""].filter(Boolean).join(" + ");
      const bar = groupBar(rows);
      const own = items[e.id], teams = [...new Set(rows.map((r) => r.item.team).filter(Boolean))].filter((x) => x !== (own && own.team));
      const lead = own && own.team ? own.team + (teams.length ? ` + ${teams.length}` : "") : "";
      const next = data.milestones.filter((m) => !m.done && m.due && m.stories.some((id) => members.some((x) => x.id === id || (items[id] && items[id].features.includes(x.id)))))[0];
      return { key: e.id, date: String(n + 1).padStart(2, "0"), title: e.title, sub: [lead, counts, bar ? `${Math.round(bar.share * 100)}%` : ""].filter(Boolean).join(" · "),
        bar, rows, due: next && next.due, href: "#/tarefas/" + encodeURIComponent("epic:" + e.id) };
    }).filter((g) => g.rows.length);
    const loose = Object.values(items).filter((i) => i.level !== "epic" && !["done", "dropped"].includes(i.state) && !i.epics.length
      && !i.features.some((f) => items[f] && items[f].epics.length));
    const rows = rowsOf(loose);
    return rows.length ? [...byEpic, { key: "none", title: "Fora de épico", sub: plural(rows.length, "linha", "linhas"), bar: groupBar(rows), rows }] : byEpic;
  }
  const byTeam = new Map();
  Object.values(items).filter((i) => i.level !== "epic" && !["done", "dropped"].includes(i.state)).forEach((i) => {
    const key = i.team || "Sem time";
    byTeam.set(key, [...(byTeam.get(key) || []), i]);
  });
  return [...byTeam].sort(([a], [b]) => (a === "Sem time") - (b === "Sem time") || a.localeCompare(b)).map(([name, members]) => {
    const rows = rowsOf(members);
    return { key: name, title: name, sub: plural(rows.length, "linha", "linhas"), bar: groupBar(rows), rows };
  }).filter((g) => g.rows.length);
}

function alsoText(data, id, here) {
  const others = data.milestones.filter((m) => m.id !== here && !m.done && m.stories.includes(id));
  if (!others.length) return "";
  return others.length === 1 ? `também em ${others[0].name}` : `+${others.length} marcos`;
}

// ---- carga ------------------------------------------------------------------------------------------------------

function loadRows(data, count, filters) {
  const items = Object.values(data.items).filter((i) => i.start && !["done", "dropped"].includes(i.state) && i.person
    && (!filters.kind || i.type_id === filters.kind) && (!filters.team || i.team_id === filters.team));
  const byTeam = new Map();
  items.forEach((i) => {
    const team = i.person_team || i.team || "Sem time";
    const people = byTeam.get(team) || new Map();
    const unit = count === "epicos" ? i.epics[0] || (i.features[0] && (data.items[i.features[0]] || {}).epics || [])[0] : i.features[0];
    people.set(i.person, [...(people.get(i.person) || []), { ...i, unit: unit || i.id }]);
    byTeam.set(team, people);
  });
  return [...byTeam].sort(([a], [b]) => a.localeCompare(b)).map(([team, people]) => ({
    team, people: [...people].sort(([a], [b]) => a.localeCompare(b)).map(([name, own]) => ({ name, own })),
  }));
}

const inWeek = (i, week) => parse(i.start) < week + 7 * DAY && parse(i.end) >= week;
const loadTone = (n, limit) => (n > limit ? "over" : n === limit ? "at" : n > limit / 2 ? "near" : "low");

function Load({ data, axis, count, limit, filters, shut, toggle }) {
  const teams = loadRows(data, count, filters);
  const unit = count === "epicos" ? ["épico", "épicos"] : ["feature", "features"];
  const counted = (own, week) => new Set(own.filter((i) => inWeek(i, week)).map((i) => i.unit)).size;
  const peak = (own) => Math.max(0, ...axis.weeks.map((w) => counted(own, w)));
  const people = teams.flatMap((t) => t.people.map((p) => ({ ...p, team: t.team, weeks: axis.weeks.filter((w) => w + 7 * DAY > parse(data.today)).map((w) => [w, counted(p.own, w)]) })));
  const over = people.map((p) => ({ ...p, above: p.weeks.filter(([, n]) => n > limit) })).filter((p) => p.above.length);
  const cells = (own, cap) => axis.weeks.map((w) => {
    const n = counted(own, w);
    return n ? html`<span class=${"load load-" + loadTone(n, cap)} style=${{ left: axis.x(w) + 1 + "px", width: axis.x(w + 7 * DAY) - axis.x(w) - 2 + "px" }}>${n}</span>` : null;
  });
  return html`${over.length ? html`<${Card} data-test="over-limit"><header class="card-head start"><h2>Acima do limite daqui em diante</h2>
      <span class="note">${over.length === 1 ? "1 pessoa passa" : `${over.length} pessoas passam`} do limite de ${limit} ${unit[limit === 1 ? 0 : 1]} ${limit === 1 ? "simultâneo" : "simultâneos"} por pessoa.</span></header>
      <div class="over">${over.map((p) => html`<div><strong>${p.name} · ${p.team}</strong><span>${plural(p.above.length, "semana acima", "semanas acima")}, a partir de ${dayMonth(iso(p.above[0][0]))} · pico ${Math.max(...p.above.map(([, n]) => n))} de ${limit} ${unit[limit === 1 ? 0 : 1]}</span></div>`)}</div><//>` : null}
    <section class="card card-flush" aria-label="Carga"><${Frame} data=${data} axis=${axis} head="Time e pessoa" sub=${`${plural(teams.length, "time", "times")} · ${plural(people.length, "pessoa", "pessoas")}`}>
      ${teams.map((t) => {
        const own = t.people.flatMap((p) => p.own), open = !shut.includes(t.team);
        return html`<div class="gantt-row of-epic"><div class="gantt-left"><button type="button" class="fold" aria-expanded=${open} aria-label=${`${open ? "Recolher" : "Abrir"} ${t.team}`} onClick=${() => toggle(t.team)}>${open ? "▾" : "▸"}</button>
            <div class="gantt-name"><strong>${t.team}</strong><span class="sub">limite ${plural(limit * t.people.length, ...unit)} · pico ${peak(own)}</span></div></div>
            <div class="gantt-lane">${cells(own, limit * t.people.length)}</div></div>
          ${open ? t.people.map((p) => html`<div class="gantt-row"><div class="gantt-left"><span class=${"dot" + (peak(p.own) > limit ? " dot-critical" : "")} aria-hidden="true"></span>
              <div class="gantt-name"><span>${p.name}</span><span class="sub">limite ${plural(limit, ...unit)} · pico ${peak(p.own)}</span></div></div>
            <div class="gantt-lane">${cells(p.own, limit)}</div></div>`) : null}`;
      })}<//>
      ${teams.length ? null : html`<p class="lane-empty">Nenhuma spec datada com responsável.</p>`}
      <div class="legend"><${Keys} group="Épico" /><span>Carga:</span><span><span class="swatch load-low"></span>até metade do limite</span><span><span class="swatch load-near"></span>perto do limite</span>
        <span><span class="swatch load-at"></span>no limite</span><span><span class="swatch load-over"></span>acima do limite</span></div></section>`;
}

export const Keys = ({ group }) => html`<span><span class="swatch-epic"></span>${group} (cor de destaque = concluído)</span><span><span class="swatch seg-done"></span>Concluída</span>
  <span><span class="swatch seg-build"></span>Execução e revisão</span><span><span class="swatch seg-design"></span>Desenho e triagem</span>
  <span><span class="swatch seg-blocked"></span>Bloqueada</span><span><span class="swatch-goal"></span>Marco</span><span><span class="step-mark"></span>Etapa humana</span>`;

// As barras em tabela: o que a linha do tempo diz por posição e cor, por escrito, com dependências, caminho crítico e atraso.
function BarTable({ bars, steps }) {
  if (!bars.length && !steps.length) return null;
  const named = Object.fromEntries(steps.map((s) => ["step:" + s.id, s.name]));
  return html`<details class="card" data-test="gantt-table"><summary>As mesmas barras em tabela</summary><div class="scroll-x"><table class="table">
    <thead><tr><th>Spec</th><th>Início</th><th>Fim</th><th>Situação</th><th>Depois de</th><th>Caminho</th><th>Atraso</th></tr></thead>
    <tbody>${bars.map((b) => html`<tr data-bar-row=${b.id}><td>#${b.id} ${b.title}</td><td class="num">${b.milestone ? "só a meta" : shortDate(b.start)}</td><td class="num">${shortDate(b.end)}</td>
      <td>${STATE[b.state]}</td><td>${[...b.depends_on.map((d) => "#" + d), ...b.waits_for.map((d) => named[d] || d)].join(", ")}</td><td>${b.critical ? "crítico" : "fora do crítico"}</td><td>${b.slip_days ? plural(b.slip_days, "dia", "dias") : "nenhum"}</td></tr>`)}
      ${steps.map((s) => html`<tr data-step-row=${s.id}><td>Etapa humana: ${s.name}</td><td class="num">—</td><td class="num">${s.day ? shortDate(s.day) : "sem data"}</td>
        <td>${STEP[s.state]}</td><td></td><td>${s.critical ? "crítico" : "fora do crítico"}</td><td>—</td></tr>`)}</tbody></table></div></details>`;
}

// ---- quadro -----------------------------------------------------------------------------------------------------

export function Frame({ data, axis, head, sub, children }) {
  return html`<div class="gantt" data-test="gantt" tabindex="0" role="region" aria-label="Linha do tempo das specs">
    <div class="gantt-inner" style=${{ minWidth: LEFT + axis.width + "px" }}>
      <div class="gantt-today" data-test="today-line" data-today=${data.today} style=${{ left: LEFT + axis.x(parse(data.today)) + "px" }}><span>hoje · ${shortDate(data.today)}</span></div>
      <div class="gantt-head"><div class="gantt-left">${head}<span class="sub">${sub}</span></div>
        <div class="gantt-lane">${axis.months.map((t) => html`<span class="gantt-month" style=${{ left: axis.x(t) + "px" }}>${MONTH[new Date(t).getUTCMonth()]} ${String(new Date(t).getUTCFullYear()).slice(2)}</span>`)}
          ${axis.weeks.map((t) => html`<span class="gantt-week" data-tick=${iso(t)} style=${{ left: axis.x(t) + "px" }}>${data.zoom === "week" ? `${iso(t).slice(8)}.${iso(t).slice(5, 7)}` : ""}</span>`)}</div></div>
      ${children}
    </div></div>`;
}

export function SpecRow({ row, axis, zoom }) {
  const i = row.item;
  const share = percent(i.tasks) || 0;
  const left = i.start ? axis.x(parse(i.start)) : 0;
  const width = i.start ? Math.max(8, axis.x(parse(i.end) + DAY) - left) : 0;
  return html`<div class="gantt-row" data-bar=${i.id}>
    <div class="gantt-left"><span class=${"dot " + (FILL[i.state] ? "dot-" + FILL[i.state] : "")} aria-hidden="true"></span>
      <div class="gantt-name"><a href=${specHref(i.id)} title=${i.title}>${i.title}</a><span class="sub">${[row.sub, i.start ? "" : "sem data"].filter(Boolean).join(" · ")}${row.say ? null : html`<span class="sr-only"> ${STATE[i.state]}</span>`}</span></div></div>
    <div class="gantt-lane">${i.start ? html`<span class=${"gantt-bar bar-" + i.state} title=${`#${i.id} ${i.title}: ${shortDate(i.start)} a ${shortDate(i.end)} · ${STATE[i.state]}`}
      style=${{ left: left + "px", width: width + "px" }}>${i.state === "design" ? html`<i style=${{ width: share + "%" }}></i>` : null}<span>${width > 40 && zoom === "week" ? share + "%" : ""}</span></span>` : null}</div></div>`;
}

// Uma etapa humana: trabalho que nenhum agente faz e que segura uma spec, um marco ou o projeto. Losango vazado, nunca
// uma barra, para não se confundir com uma spec nem com um marco.
export const STEP = { proposed: "Proposta por agente", open: "Em aberto", done: "Concluída", dropped: "Dispensada" };
const stepText = (s) => [s.day ? dayMonth(s.day) : "sem data", STEP[s.state], s.owner || "sem responsável",
  s.critical ? "no caminho crítico" : "", s.result || ""].filter(Boolean).join(" · ");

export function StepRow({ step: s, axis }) {
  return html`<div class="gantt-row" data-step=${s.id}>
    <div class="gantt-left"><span class="step-mark" aria-hidden="true"></span>
      <div class="gantt-name"><span title=${s.name}>${s.name}</span><span class="sub" title=${stepText(s)}>${stepText(s)}</span></div></div>
    <div class="gantt-lane">${s.day ? html`<span class=${"gantt-step" + (["done", "dropped"].includes(s.state) ? " closed" : "")}
      title=${`Etapa humana: ${s.name} · ${stepText(s)}`} style=${{ left: axis.x(parse(s.day)) - 7 + "px" }}></span>` : null}</div></div>`;
}

const byDay = (a, b) => (a.day || "9999").localeCompare(b.day || "9999");

export function StepGroup({ steps, axis, open, onToggle, missing }) {
  const held = steps.filter((s) => ["proposed", "open"].includes(s.state));
  const shown = [...(missing ? held : steps)].sort(byDay);
  if (!shown.length) return null;
  const left = held.length;
  return html`<${GroupRow} group=${{ key: "steps", title: "Etapas humanas", sub: `${plural(left, "em aberto", "em aberto")} de ${steps.length}` }}
      axis=${axis} open=${open} onToggle=${onToggle} />
    ${open ? shown.map((s) => html`<${StepRow} key=${"step/" + s.id} step=${s} axis=${axis} />`) : null}`;
}

export function GroupRow({ group, axis, open, onToggle }) {
  const left = group.bar ? axis.x(parse(group.bar.start)) : 0;
  const width = group.bar ? Math.max(8, axis.x(parse(group.bar.end) + DAY) - left) : 0;
  return html`<div class=${"gantt-row of-epic" + (group.tone ? " edge-" + group.tone : "")} data-group=${group.key}>
    <div class="gantt-left"><button type="button" class="fold" aria-expanded=${open} aria-label=${`${open ? "Recolher" : "Abrir"} ${group.title}`} onClick=${onToggle}>${open ? "▾" : "▸"}</button>
      ${group.date ? html`<span class="note num">${group.date}</span>` : null}
      <div class="gantt-name">${group.href ? html`<a href=${group.href} title=${group.title}>${group.title}</a>` : html`<strong>${group.title}</strong>`}<span class="sub">${group.sub}</span></div></div>
    <div class="gantt-lane">${group.bar ? html`<span class="gantt-epic" style=${{ left: left + "px", width: width + "px" }}><span style=${{ width: Math.round(group.bar.share * 100) + "%" }}></span></span>` : null}
      ${group.due ? html`<span class="gantt-goal" title=${"Marco " + dayMonth(group.due)} style=${{ left: axis.x(parse(group.due)) - 7 + "px" }}></span>` : null}</div></div>`;
}

const HEAD = { marcos: "Marco e stories", epicos: "Épico e features", times: "Time e features" };

function Summary({ data }) {
  const soon = iso(parse(data.today) + SOON * DAY);
  const risk = data.milestones.filter((m) => m.situation && ["risk", "late"].includes(m.situation.key) && m.due && m.due <= soon);
  const blocked = Object.values(data.items).filter((i) => i.state === "blocked" && i.level !== "epic");
  const names = (list) => list.slice(0, 3).map((x) => x.name || x.title).join(" · ");
  return html`<div class="kpis">
    ${data.milestones.length ? html`<${Kpi} label="Marcos em risco nas próximas 4 semanas" value=${risk.length} text=${names(risk) || "nenhum"} />` : null}
    <${Kpi} label="Itens bloqueados" value=${blocked.length} text=${names(blocked) || "nenhum"} /></div>`;
}

export function GanttView({ tick }) {
  const [mode, setMode] = useState("");
  const [zoom, setZoom] = useState("week");
  const [kind, setKind] = useState("");
  const [team, setTeam] = useState("");
  const [project, setProject] = useState("");
  const [missing, setMissing] = useState(true);
  const [count, setCount] = useState("epicos");
  const [limit, setLimit] = useState(2);
  const [closed, setClosed] = useState(null);
  const res = useResource(`${BASE}/gantt?zoom=${zoom}${project ? "&project=" + encodeURIComponent(project) : ""}`, tick);
  const [held, setHeld] = useState(null);
  const data = res.data || (res.loading ? held : null);
  if (res.data && res.data !== held) setHeld(res.data);
  return html`<${Page} crumbs=${[{ text: "Specs" }, { text: "Gantt" }]} title="Gantt"
      lead="Specs no tempo. Em Marcos, cada data de entrega mostra as stories que faltam para ela, venham do épico que vierem. Épicos e Times mostram as features. Carga compara o trabalho simultâneo de cada pessoa com o limite.">
    <${ResourceView} resource=${{ ...res, data }}>${(d) => {
      const active = mode || (d.milestones.length ? "marcos" : "epicos");
      const filters = { kind: active === "marcos" ? kind : "", team, missing };
      const groups = active === "carga" ? [] : groupsOf(d, active, filters);
      const shut = closed || (active === "marcos" ? d.milestones.filter((m) => m.done).map((m) => m.id) : []);
      const toggle = (id) => setClosed(shut.includes(id) ? shut.filter((c) => c !== id) : [...shut, id]);
      const dates = [...Object.values(d.items).flatMap((i) => (i.start ? [i.start, i.end] : [])), ...d.milestones.map((m) => m.due).filter(Boolean), ...d.steps.map((s) => s.day).filter(Boolean)];
      const axis = scale(dates, d.today, zoom);
      const heads = active === "marcos" ? plural(groups.length, "marco", "marcos") : active === "epicos" ? plural(groups.filter((g) => g.key !== "none").length, "épico", "épicos") : plural(groups.length, "time", "times");
      const listed = active === "marcos" ? plural(new Set(groups.flatMap((g) => g.rows.map((r) => r.item.id))).size, "story aberta na lista", "stories abertas na lista")
        : plural(groups.reduce((n, g) => n + g.rows.filter((r) => r.item.level === "feature" && !["done", "dropped"].includes(r.item.state)).length, 0), "feature aberta", "features abertas");
      return html`
      <div class="toolbar">
        <span class="field">Linhas <${Segmented} label="Linhas" options=${MODES} value=${active} onPick=${(m) => { setMode(m); setClosed(null); }} test="gantt-mode" /></span>
        ${active === "carga" ? html`<span class="field">Contar <${Segmented} label="Contar" options=${[["epicos", "Épicos"], ["features", "Features"]]} value=${count} onPick=${setCount} /></span>
          <span class="field">Limite por pessoa <${Segmented} label="Limite por pessoa" options=${[[1, "1"], [2, "2"], [3, "3"]]} value=${limit} onPick=${setLimit} /></span>` : null}
        <${Segmented} label="Escala" options=${[["week", "Semanas"], ["month", "Meses"]]} value=${zoom} onPick=${setZoom} test="gantt-zoom" />
        ${active === "marcos" && d.types.length ? html`<${Select} label="Tipo" value=${kind} all="Todos" options=${d.types.map((t) => [t.id, t.name])} onPick=${setKind} test="gantt-type" />` : null}
        ${active === "marcos" ? html`<label class="field"><input type="checkbox" checked=${missing} onChange=${(e) => setMissing(e.target.checked)} /> Só o que falta</label>` : null}
        ${d.projects.length ? html`<${Select} label="Projeto" value=${project} all="Todos" options=${d.projects.map((p) => [p.id, p.name])} onPick=${setProject} test="gantt-project" />` : null}
        ${d.teams.length ? html`<${Select} label="Time" value=${team} all="Todos" options=${d.teams.map((t) => [t.id, t.name])} onPick=${setTeam} />` : null}
        <button type="button" class="btn" onClick=${() => setClosed([])}>Expandir tudo</button>
        <button type="button" class="btn" onClick=${() => setClosed(active === "carga" ? loadRows(d, count, filters).map((t) => t.team) : ["steps", ...groups.map((g) => g.key)])}>Recolher tudo</button>
        <a class="btn primary" href="#/portfolio">Priorizar no Portfólio</a></div>
      ${active === "carga" ? html`<${Load} data=${d} axis=${axis} count=${count} limit=${limit} filters=${filters} shut=${shut} toggle=${toggle} />` : groups.length || d.steps.length ? html`
        <section class="card card-flush" aria-label="Linha do tempo"><${Frame} data=${d} axis=${axis} head=${HEAD[active]}
            sub=${`${heads} · ${listed}`}>
          <${StepGroup} steps=${d.steps} missing=${active === "marcos" && missing} axis=${axis} open=${!shut.includes("steps")} onToggle=${() => toggle("steps")} />
          ${groups.map((g) => html`<${GroupRow} key=${"g" + g.key} group=${g} axis=${axis} open=${!shut.includes(g.key)} onToggle=${() => toggle(g.key)} />
            ${shut.includes(g.key) ? null : g.rows.map((r) => html`<${SpecRow} key=${g.key + "/" + r.item.id} row=${r} axis=${axis} zoom=${zoom} />`)}`)}<//>
          <div class="legend"><${Keys} group=${active === "marcos" ? "Marco" : active === "epicos" ? "Épico" : "Time"} /></div></section>`
        : html`<${Card}><p data-test="gantt-empty">Nada para desenhar com estes filtros${d.reason ? `: ${d.reason}` : ""}.</p><//>`}
      <${Summary} data=${d} />
      <${BarTable} bars=${d.bars} steps=${d.steps} />`;
    }}<//><//>`;
}
