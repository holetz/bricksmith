// A tela "Deploy": escolha dos módulos, plano do `cq deploy` e confirmação. Lê `modules` e `plan?modules=…` e só
// escreve por `apply` com o `planId` do plano mostrado: o servidor recusa um plano que mudou
// (sp-deploy-plan-changed) e um segundo deploy em curso (sp-deploy-busy).
import { html, api, useState, useResource, ResourceView, Page } from "/static/js/kit.js";

const CHANGES = { create: "criar", update: "atualizar", delete: "remover", edited: "editado no alvo",
  adopt: "adotar", mode: "modo", settings: "settings", mcp: "mcp", manifest: "manifesto", seed: "semente" };
const ALWAYS = "quenching-specs";

function Versions({ mods }) {
  if (!mods.deployed) return html`<p data-test="versions">Este projeto não tem deploy do quenching (app ${mods.version}).</p>`;
  const badge = mods.compatible === false
    ? html`<span class="chip dep-bad">incompatível: parte maior diferente — atualize pelo plano abaixo</span>`
    : mods.installedVersion !== mods.version ? html`<span class="chip dep-warn">há atualização</span>`
      : html`<span class="chip dep-ok">em dia</span>`;
  return html`<p data-test="versions">Instalada: ${mods.installedVersion || "—"} · App: ${mods.version} ${badge}</p>`;
}

function Plan({ plan }) {
  const changes = (plan.changes || []).filter((c) => c.change !== "unchanged");
  const counts = {};
  for (const c of changes) counts[c.change] = (counts[c.change] || 0) + 1;
  const summary = Object.entries(counts).map(([k, n]) => `${n} ${CHANGES[k] || k}`).join(" · ");
  const jump = plan.versionJump;
  return html`<div class="card dep-plan" data-test="plan">
    ${jump && jump.from !== jump.to ? html`<p class=${jump.major ? "dep-bad" : ""}>Versão: ${jump.from || "sem deploy"} → ${jump.to}${jump.major ? " (salto de versão maior)" : ""}</p>` : null}
    <p class="meta" role="status">${changes.length ? `${changes.length} mudança(s): ${summary}` : "Nada a mudar: o projeto está em dia com o app."}</p>
    ${changes.length ? html`<ul class="dep-changes">${changes.map((c) => html`<li key=${c.path}><span class="chip">${CHANGES[c.change] || c.change}</span> <code>${c.path}</code></li>`)}</ul>` : null}
    ${(plan.conflicts || []).length ? html`<div class="state-view error" role="alert">
      <p>Conflitos — o deploy não roda até resolvê-los no terminal:</p>
      <ul>${plan.conflicts.map((c) => html`<li key=${c.path}><code>${c.path}</code> — ${c.why || ""}</li>`)}</ul></div>` : null}
    ${(plan.warnings || []).length ? html`<ul class="dep-notes">${plan.warnings.map((w) => html`<li key=${w}>${w}</li>`)}</ul>` : null}
  </div>`;
}

function Deploy({ panel, mods, readOnly, onApplied }) {
  const [chosen, setChosen] = useState(() => new Set(
    mods.deployed ? [...mods.installed, ALWAYS] : [...mods.modules.filter((m) => m.core).map((m) => m.name), ALWAYS]));
  const [plan, setPlan] = useState(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const base = `/api/panels/${encodeURIComponent(panel.id)}`;
  const selection = () => mods.modules.map((m) => m.name).filter((n) => chosen.has(n));
  const toggle = (name, on) => {
    const next = new Set(chosen);
    if (on) next.add(name); else next.delete(name);
    setChosen(next); setPlan(null); setNotice("");
  };
  const show = async () => {
    setNotice("Calculando o plano…");
    try {
      setPlan(await api(`${base}/plan?modules=${encodeURIComponent(selection().join(","))}`));
      setNotice("Revise o plano; nada é escrito sem confirmação.");
    } catch (e) { setPlan(null); setNotice("Plano indisponível: " + (e.message || e.code)); }
  };
  const apply = async () => {
    setBusy(true); setNotice("Aplicando o deploy…");
    try {
      const r = await api(`${base}/apply`, { method: "POST", body: { modules: selection(), planId: plan.planId } });
      setPlan(null);
      setNotice(`Deploy gravado (${r.version}). Confira o diff no git antes de commitar e reinicie o portal: este processo segue com o código antigo.`);
      onApplied();
    } catch (e) {
      if (e.code === "sp-deploy-plan-changed" && e.body && e.body.plan) {
        setPlan(e.body.plan);
        setNotice("O plano mudou desde que foi mostrado; revise e confirme de novo.");
      } else {
        setNotice("Recusado: " + (e.message || e.code) + (e.body && e.body.remedy ? " — " + e.body.remedy : ""));
      }
    }
    setBusy(false);
  };
  const pending = plan && (plan.changes || []).some((c) => c.change !== "unchanged");
  const blocked = readOnly || busy || !pending || (plan.conflicts || []).length > 0;
  return html`<div class="dep">
    <${Versions} mods=${mods} />
    <p class="meta">Marque os módulos, veja o plano do <code>cq deploy</code> e confirme. Um deploy por vez; o portal não faz commit do que o deploy escrever.</p>
    ${readOnly ? html`<p class="notice" role="status">Somente leitura: o portal foi aberto sem escritas.</p>` : null}
    <ul class="card card-flush dep-list">${mods.modules.map((m) => html`<li class="dep-row" key=${m.name}>
      <label><input type="checkbox" checked=${chosen.has(m.name)} disabled=${m.name === ALWAYS}
        onChange=${(e) => toggle(m.name, e.target.checked)} /> <code>${m.name}</code></label>
      ${m.installed ? html` <span class="chip dep-ok">instalado</span>` : null}
      ${m.core ? html` <span class="chip">núcleo</span>` : null}
      ${m.name === ALWAYS ? html` <span class="meta">sempre instalado</span>` : null}
      <p class="meta">Skills: ${m.skills.length ? m.skills.join(", ") : "—"}</p></li>`)}</ul>
    <div class="dep-actions">
      <button type="button" class="btn" disabled=${busy} onClick=${show}>Ver plano</button>
      <button type="button" class="btn primary" disabled=${blocked} onClick=${apply}>Confirmar e aplicar</button>
    </div>
    <p class="meta" role="status" data-test="notice">${notice}</p>
    ${plan ? html`<${Plan} plan=${plan} />` : null}
  </div>`;
}

export default function DeployScreen({ panel, tick }) {
  const mods = useResource(`/api/panels/${encodeURIComponent(panel.id)}/modules`, tick);
  const shell = useResource("/api/shell", tick);
  return html`<${Page} crumbs=${[{ text: "Suporte" }, { text: "Deploy" }]} title="Deploy"
      lead="Os módulos do quenching neste projeto, o plano do que muda e a confirmação.">
    <section class="dep" data-test="deploy">
    <${ResourceView} resource=${mods}>${(data) => html`<${Deploy} panel=${panel} mods=${data}
      readOnly=${Boolean(shell.data && shell.data.read_only)} onApplied=${mods.reload} />`}<//>
  </section><//>`;
}
