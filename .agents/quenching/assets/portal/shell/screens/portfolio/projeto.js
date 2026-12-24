// A tela "Projeto": os épicos, marcos e specs de um projeto numa linha do tempo construída sobre os marcos. Cada marco é
// um losango na sua data, com as specs que faltam abaixo; só uma spec com data ganha barra; as sem marco ficam num grupo
// à parte. O endereço é "#/portfolio/projeto/<id>". As contagens são as do `cq specs projects` e `milestones`.
import { html, useState, useResource, ResourceView, Page, Card, Kpi, Select, plural, dayMonth, EffortTotals, NotesCard } from "/static/js/kit.js";
import { BASE } from "/static/screens/portfolio/common.js";
import { scale, Frame, GroupRow, SpecRow, StepGroup, Keys, STATE } from "/static/screens/portfolio/gantt.js";

const span = (items) => {
  const dated = items.filter((i) => i.start);
  return dated.length ? { start: dated.map((i) => i.start).sort()[0], end: dated.map((i) => i.end).sort().pop() } : null;
};
const barOf = (items, share) => {
  const range = span(items);
  return range && { ...range, share };
};
const rowOf = (item) => ({ item, say: true, sub: [item.type, STATE[item.state], item.person].filter(Boolean).join(" · ") });

// Os grupos da linha do tempo: um por marco, as specs sem marco e os épicos com as features.
function groupsOf(p) {
  const groups = p.milestones.map((m) => ({
    key: "m-" + m.id, date: dayMonth(m.due) || "sem data", title: m.name, due: m.due, href: "#/portfolio/marcos/" + encodeURIComponent(m.id),
    tone: m.situation && m.situation.tone, shut: Boolean(m.delivered),
    sub: [m.totals.remaining ? `faltam ${m.totals.remaining} de ${plural(m.totals.total, "story", "stories")}` : `entregue · ${plural(m.totals.total, "story", "stories")}`,
      m.situation && m.totals.remaining ? m.situation.word.toLowerCase() : "", m.outside ? `${m.outside} fora deste projeto` : ""].filter(Boolean).join(" · "),
    bar: barOf(m.specs, m.totals.total ? m.totals.done / m.totals.total : 0),
    rows: m.specs.map(rowOf),
  }));
  if (p.loose.length) {
    groups.push({ key: "loose", title: "Sem marco", sub: plural(p.loose.length, "story em aberto", "stories em aberto"),
      bar: barOf(p.loose, 0), rows: p.loose.map(rowOf) });
  }
  if (p.composites.length) {
    groups.push({ key: "composites", title: "Épicos e features", sub: plural(p.composites.length, "item", "itens"), bar: barOf(p.composites, 0),
      rows: p.composites.map((c) => ({ item: { ...c, tasks: c.progress }, say: true,
        sub: [c.level === "epic" ? "Épico" : "Feature", `${c.progress.done} de ${c.progress.total} concluídas`].join(" · ") })) });
  }
  return groups;
}

function Timeline({ project, today }) {
  const [toggled, setToggled] = useState([]);
  const groups = groupsOf(project);
  const specs = groups.flatMap((g) => g.rows.map((r) => r.item));
  const dates = [...specs.flatMap((i) => (i.start ? [i.start, i.end] : [])), ...project.milestones.map((m) => m.due).filter(Boolean),
    ...project.steps.map((s) => s.day).filter(Boolean)];
  const axis = scale(dates, today, "week");
  if (!groups.length && !project.steps.length) return html`<${Card}><p data-test="project-empty">Este projeto não tem marco, etapa nem spec em aberto.</p><//>`;
  const flip = (key) => setToggled(toggled.includes(key) ? toggled.filter((k) => k !== key) : [...toggled, key]);
  return html`<section class="card card-flush gantt-project" aria-label="Linha do tempo do projeto">
    <${Frame} data=${{ today, zoom: "week" }} axis=${axis} head="Marco e specs" sub=${plural(project.milestones.length, "marco", "marcos")}>
      <${StepGroup} steps=${project.steps} axis=${axis} open=${!toggled.includes("steps")} onToggle=${() => flip("steps")} />
      ${groups.map((g) => {
        const open = Boolean(g.shut) === toggled.includes(g.key);
        return html`<${GroupRow} key=${g.key} group=${g} axis=${axis} open=${open}
            onToggle=${() => flip(g.key)} />
          ${open ? g.rows.map((r) => html`<${SpecRow} key=${g.key + "/" + r.item.id} row=${r} axis=${axis} zoom="week" />`) : null}`;
      })}<//>
    <div class="legend"><${Keys} group="Marco" /></div></section>`;
}

function Project({ p, today, tick }) {
  return html`<${Card} data-test="project-head"><h2>${p.name}</h2>
      ${p.goal ? html`<p>${p.goal}</p>` : null}
      <span class="note">${[p.owner ? `Dono ${p.owner}` : "", p.state === "paused" ? "Pausado" : p.state === "done" ? "Concluído" : "Ativo"].filter(Boolean).join(" · ")}</span><//>
    <div class="kpis" data-test="project-progress">
      <${Kpi} label="Stories" value=${p.totals.total} text=${`${p.totals.done} concluídas`} bar=${[["done", p.totals.done], ["blocked", p.totals.blocked], ["design", p.totals.remaining - p.totals.blocked]]} />
      <${Kpi} label="Falta" value=${p.totals.remaining} text=${plural(p.totals.blocked, "bloqueada", "bloqueadas")} />
      <${Kpi} label="Avanço" value=${p.totals.total ? `${Math.round((p.totals.done / p.totals.total) * 100)}%` : "—"} /></div>
    <${EffortTotals} path=${`${BASE}/effort-project?id=${encodeURIComponent(p.id)}`} tick=${tick} key=${"effort-" + p.id} />
    <${Timeline} project=${p} today=${today} key=${p.id} />
    <${NotesCard} kind="project" id=${p.id} tick=${tick} key=${"notes-" + p.id} />
    ${p.unresolved.length ? html`<p class="notice" role="status">Não estão no store: ${p.unresolved.join(", ")}</p>` : null}
    ${p.foreign.length ? html`<p class="notice" role="status">De outro repositório, fora das contagens: ${p.foreign.join(", ")}</p>` : null}`;
}

export function ProjetoView({ tick, item }) {
  const res = useResource(`${BASE}/projeto${item ? "?id=" + encodeURIComponent(item) : ""}`, tick);
  const [held, setHeld] = useState(null);
  const data = res.data || (res.loading ? held : null);
  if (res.data && res.data !== held) setHeld(res.data);
  const pick = (id) => { location.hash = "#/portfolio/projeto/" + encodeURIComponent(id); };
  return html`<${Page} crumbs=${[{ text: "Specs" }, { text: "Projeto" }]} title="Projeto"
      lead="Os épicos, marcos e specs de um projeto numa linha do tempo, com o que já foi feito e o que falta."
      actions=${data && data.projects.length > 1 && data.selected
        ? html`<${Select} label="Projeto" value=${data.selected.id} options=${data.projects.map((p) => [p.id, p.name])} onPick=${pick} test="project-pick" />` : null}>
    <${ResourceView} resource=${{ ...res, data }}>${(d) => (d.selected ? html`<${Project} p=${d.selected} today=${d.today} tick=${tick} />`
      : html`<${Card} data-test="no-project"><h2>Nenhum projeto declarado</h2>
          <p>Um projeto liga épicos, features, marcos e specs. Crie um com <code>cq specs project-set</code>.</p><//>`)}<//><//>`;
}
