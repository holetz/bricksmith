/* Página Módulos da interface nova (#/modules): escolha dos módulos, plano do `cq deploy` e
   confirmação (decisão D4 do épico 732). Lê GET /api/modules e /api/deploy-plan?modules=…, e só
   escreve por POST /api/deploy com o planId do plano mostrado: o servidor recusa um plano que
   mudou (sp-deploy-plan-changed) e um segundo deploy em curso (sp-deploy-busy). Script próprio,
   carregado antes do ui.js, que chama window.QUIViews.modules(route, { h, api, base }).
   Monta o DOM só por h() e não guarda token: o cookie do portal vai com credentials same-origin. */
(function () {
  "use strict";
  const CHANGES = { create: "criar", update: "atualizar", delete: "remover", edited: "editado no alvo",
    adopt: "adotar", mode: "modo", settings: "settings", mcp: "mcp", manifest: "manifesto", seed: "semente" };

  /* Its own request, not ui.js's api(): a plan with conflicts answers 200 with ok:false and must
     still be shown, and the write goes out only from this file. */
  async function request(base, route, data) {
    let res, body;
    const opts = data === undefined ? { credentials: "same-origin" } : { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) };
    try {
      res = await fetch(base + "/api/" + route, opts);
      body = await res.json();
    } catch (e) {
      return { ok: false, code: "network", message: "o servidor do portal não respondeu" };
    }
    if (!res.ok && body.ok !== false) body.ok = false;
    return body;
  }

  function versionLine(h, mods) {
    if (!mods.deployed) return h("p", { class: "dep-versions" }, `Este projeto não tem deploy do quenching (app ${mods.version}).`);
    const badge = mods.compatible === false
      ? h("span", { class: "chip dep-bad" }, "incompatível: parte maior diferente — atualize pelo plano abaixo")
      : mods.installedVersion !== mods.version ? h("span", { class: "chip dep-warn" }, "há atualização")
        : h("span", { class: "chip dep-ok" }, "em dia");
    return h("p", { class: "dep-versions" }, `Instalada: ${mods.installedVersion || "—"} · App: ${mods.version} `, badge);
  }

  function jumpLine(h, jump) {
    if (!jump || jump.from === jump.to) return null;
    return h("p", { class: jump.major ? "dep-jump dep-bad" : "dep-jump" },
      `Versão: ${jump.from || "sem deploy"} → ${jump.to}` + (jump.major ? " (salto de versão maior)" : ""));
  }

  function planBlock(h, plan) {
    const changes = (plan.changes || []).filter((c) => c.change !== "unchanged");
    const counts = {};
    for (const c of changes) counts[c.change] = (counts[c.change] || 0) + 1;
    const summary = Object.entries(counts).map(([k, n]) => `${n} ${CHANGES[k] || k}`).join(" · ");
    return h("div", { class: "dep-plan" },
      jumpLine(h, plan.versionJump),
      h("p", { class: "meta", role: "status" }, changes.length ? `${changes.length} mudança(s): ${summary}` : "Nada a mudar: o projeto está em dia com o app."),
      changes.length ? h("ul", { class: "dep-changes" }, changes.map((c) => h("li", {},
        h("span", { class: "chip" }, CHANGES[c.change] || c.change), " ", h("code", {}, c.path)))) : null,
      (plan.conflicts || []).length ? h("div", { class: "dep-conflicts", role: "alert" },
        h("p", {}, "Conflitos — o deploy não roda até resolvê-los no terminal:"),
        h("ul", {}, plan.conflicts.map((c) => h("li", {}, h("code", {}, c.path), " — " + (c.why || ""))))) : null,
      (plan.warnings || []).length ? h("ul", { class: "dep-notes" }, plan.warnings.map((w) => h("li", {}, w))) : null);
  }

  async function view(route, ctx) {
    const { h, api, base } = ctx;
    const mods = await api("modules");
    const chosen = new Set(mods.deployed ? mods.installed : mods.modules.filter((m) => m.core).map((m) => m.name));
    chosen.add("quenching-specs");
    let plan = null;
    let busy = false;
    const planBox = h("div", { class: "dep-plan-box" });
    const notice = h("p", { class: "dep-notice", role: "status" });
    const apply = h("button", { type: "button", class: "primary", disabled: true }, "Confirmar e aplicar");
    const show = h("button", { type: "button" }, "Ver plano");

    function selection() { return mods.modules.map((m) => m.name).filter((n) => chosen.has(n)); }
    function reset() { plan = null; apply.disabled = true; planBox.replaceChildren(); }
    function paint(p) {
      plan = p;
      planBox.replaceChildren(planBlock(h, p));
      const pending = (p.changes || []).some((c) => c.change !== "unchanged");
      apply.disabled = busy || !pending || (p.conflicts || []).length > 0;
    }
    async function loadPlan() {
      notice.textContent = "Calculando o plano…";
      const p = await request(base(), "deploy-plan?modules=" + encodeURIComponent(selection().join(",")));
      if (!p.changes) {
        reset();
        notice.textContent = "Plano indisponível: " + (p.message || p.code);
        return;
      }
      paint(p);
      notice.textContent = "Revise o plano; nada é escrito sem confirmação.";
    }
    async function confirmAndApply() {
      if (!plan || busy) return;
      busy = true; apply.disabled = true; show.disabled = true;
      notice.textContent = "Aplicando o deploy…";
      const r = await request(base(), "deploy", { modules: selection(), planId: plan.planId });
      busy = false; show.disabled = false;
      if (r.ok) {
        notice.textContent = `Deploy gravado (${r.version}). Confira o diff no git antes de commitar.`;
        reset();
        return;
      }
      if (r.code === "sp-deploy-plan-changed" && r.plan) {
        paint(r.plan);
        notice.textContent = "O plano mudou desde que foi mostrado; revise e confirme de novo.";
        return;
      }
      notice.textContent = "Recusado: " + (r.message || r.code) + (r.remedy ? " — " + r.remedy : "");
      if (plan) paint(plan);
    }
    show.addEventListener("click", loadPlan);
    apply.addEventListener("click", confirmAndApply);

    const rows = mods.modules.map((m) => {
      const fixed = m.name === "quenching-specs";
      const box = h("input", { type: "checkbox", id: "mod-" + m.short, checked: chosen.has(m.name), disabled: fixed });
      box.addEventListener("change", () => { if (box.checked) chosen.add(m.name); else chosen.delete(m.name); reset(); });
      return h("li", { class: "dep-row" },
        h("label", { for: "mod-" + m.short }, box, " ", h("code", {}, m.name)),
        m.installed ? h("span", { class: "chip dep-ok" }, "instalado") : null,
        m.core ? h("span", { class: "chip" }, "núcleo") : null,
        fixed ? h("span", { class: "meta" }, "sempre instalado") : null,
        h("p", { class: "meta" }, "Skills: " + (m.skills.length ? m.skills.join(", ") : "—")));
    });

    return h("section", { class: "view dep", "aria-label": "Módulos" },
      h("h2", { class: "view-title" }, "Módulos", h("span", { class: "meta" }, `${mods.installed.length} de ${mods.modules.length} instalados`)),
      versionLine(h, mods),
      h("p", { class: "meta" }, "Marque os módulos, veja o plano do ", h("code", {}, "cq deploy"),
        " e confirme. Um deploy por vez; o app não faz commit do que o deploy escrever."),
      h("ul", { class: "dep-list" }, rows),
      h("div", { class: "dep-actions" }, show, apply),
      notice, planBox);
  }

  window.QUIViews = window.QUIViews || {};
  window.QUIViews.modules = view;
})();
