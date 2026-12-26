// A tela "Início": os números de cada painel em cartões, com a fonte de cada um, a "Minha fila" (a caixa de entrada de
// todos os painéis numa lista só, com a ação primária de cada item) e o que o store registrou hoje. A ação é a escrita
// do painel dono, que continua passando pela política de papéis. O dado é o que o shell já serve em "/api/shell".
import {
  html, useResource, ResourceView, useState, Empty, api, Page, Card, Kpi, Tag, Select, ago, daysSince, clock, longDate, plural, RoleNote,
} from "/static/js/kit.js";

const WEEKDAY = ["Domingo", "Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado"];
const KIND = { approval: ["Aprovar", "accent"], decision: ["Decidir", "accent"], note: ["Notas", "accent"], step: ["Etapa humana", "neutral"] };
const STATE = { critical: ["Crítico", "critical"], attention: ["Atenção", "attention"], running: ["Em curso", "neutral"] };
const FIRST = 8;

function Item({ item, readOnly, done }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // Recusada por ter mudado: a fila não mostra o texto, então a linha passa a levar à spec em vez de aprovar de novo.
  const [changed, setChanged] = useState(false);
  const action = item.action && item.action.write ? item.action : null;
  const [word, tone] = KIND[item.kind] || STATE[item.state] || ["Ver", "neutral"];
  const run = async () => {
    setBusy(true);
    setError("");
    try {
      await api(`/api/panels/${encodeURIComponent(item.panel)}/${encodeURIComponent(action.write)}`, { method: "POST", body: action.body || {} });
      done();
    } catch (e) {
      setError(e.message);
      if (e.status === 409 && action.write === "approve") setChanged(true);
    } finally {
      setBusy(false);
    }
  };
  const href = item.href || "#/" + item.panel;
  return html`<li data-item=${item.id} data-panel-of=${item.panel}>
    <${Tag} tone=${tone}>${word}<//>
    <div class="queue-text"><a href=${href}>${item.title}</a><span class="note">${item.text}</span></div>
    <span class="note">${ago(daysSince(item.since))}</span>
    ${changed ? html`<a class="btn btn-small btn-accent" data-test="item-read" href=${href}>Ler a spec</a>`
      : action ? html`<button type="button" class="btn btn-small btn-accent" data-test="item-action" disabled=${busy || readOnly}
      title=${readOnly ? "O portal está em modo só leitura." : undefined} onClick=${run}>${action.label || action.write}</button>`
      : html`<a class="btn btn-small btn-accent" href=${href}>${item.kind === "decision" ? "Decidir" : "Ver"}</a>`}
    ${error ? html`<span class="action-error" role="alert" data-test="action-error">Não feito: ${error}</span>` : null}
  </li>`;
}

function Queue({ panels, items, readOnly, done }) {
  const [panel, setPanel] = useState("");
  const [all, setAll] = useState(false);
  const titles = Object.fromEntries(panels.map((p) => [p.id, p.title]));
  const named = [...new Set(items.map((i) => i.panel))];
  const chosen = items.filter((i) => !panel || i.panel === panel);
  const shown = all ? chosen : chosen.slice(0, FIRST);
  const note = named.length > 1
    ? html`<${Select} label="Painel" value=${panel} onPick=${setPanel} all="Todos" options=${named.map((id) => [id, titles[id] || id])} test="filter-panel" />`
    : "ordenada por gravidade e idade";
  return html`<${Card} title="Minha fila" note=${note} flush data-test="queue">
    ${!items.length ? html`<${Empty} text="Nada espera por você." />`
      : html`<ul class="queue">${shown.map((i) => html`<${Item} key=${i.panel + "/" + i.id} item=${i} readOnly=${readOnly} done=${done} />`)}</ul>`}
    ${chosen.length > shown.length ? html`<button type="button" class="more" onClick=${() => setAll(true)}>Mostrar os ${chosen.length}</button>` : null}
  <//>`;
}

function Today({ events }) {
  const today = longDate(new Date());
  const mine = events.filter((e) => longDate(new Date(e.at)) === today);
  const dot = { ok: "dot-ok", critical: "dot-critical", running: "dot-running" };
  return html`<${Card} title="Hoje" data-test="today">${mine.length
    ? html`<ul class="events">${mine.map((e) => html`<li key=${e.at + e.title}><time datetime=${e.at}>${clock(e.at)}</time>
        <span class=${"dot " + (dot[e.state] || "")} aria-hidden="true"></span>
        <a href=${e.href}><strong>${e.title}</strong><span class="note">${e.text}</span></a></li>`)}</ul>`
    : html`<p class="muted">Nenhum registro do store hoje.</p>`}<//>`;
}

export default function Inicio({ tick }) {
  const shell = useResource("/api/shell", tick);
  const now = new Date();
  const hello = now.getHours() < 5 ? "Boa noite" : now.getHours() < 12 ? "Bom dia" : now.getHours() < 18 ? "Boa tarde" : "Boa noite";
  const waiting = shell.data ? shell.data.inbox.length : 0;
  const lead = `${WEEKDAY[now.getDay()]}, ${longDate(now)}${shell.data ? " · " + (waiting ? plural(waiting, "item espera por você", "itens esperam por você") : "nada espera por você") : ""}`;
  return html`<div class="home-screen" data-test="home"><${Page} crumbs=${[{ text: "Início" }]} title=${hello} lead=${lead}>
    <${ResourceView} resource=${shell}>${(data) => html`
      <div class="kpis kpis-large" data-test="cards">${[...data.panels].sort((a, b) => b.order - a.order)
        .flatMap((p) => (p.summary.metrics || []).map((m) => html`<${Kpi} key=${p.id + m.label} ...${m} />`))}</div>
      ${!data.read_only && data.inbox.some((i) => i.kind === "approval") ? html`<${RoleNote} data=${data} writes=${[["tarefas/approve", "aprovar"]]} />` : null}
      <div class="columns-2">
        <div class="wide"><${Queue} panels=${data.panels} items=${data.inbox} readOnly=${data.read_only} done=${shell.reload} /></div>
        <div class="narrow"><${Today} events=${data.today || []} /></div>
      </div>`}<//>
  <//></div>`;
}
