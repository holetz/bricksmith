/* Ações do detalhe de uma spec na interface nova (membro M7 do épico 732): escrever uma seção,
   registrar uma descoberta e aprovar. Cada ação chama o verbo do CLI que o portal já expõe —
   POST /api/section, /api/discovery e /api/approve — com o cookie do portal e sem guardar token.
   Script próprio, carregado antes do ui.js: registra window.QUIViews.detailActions(spec, {h, api,
   base}), que o ui.js chama ao fim do detalhe e que devolve o painel (ou null). A aprovação é só
   do servidor: ele checa o gate `ready` e carimba `by=human`; a recusa lista o que falta. */
(function () {
  "use strict";
  const APPROVABLE = ["captured", "ready"];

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

  function refusal(r) {
    const missing = (r.missing || []).length ? " (faltam: " + r.missing.join(", ") + ")" : "";
    return "Recusado: " + (r.message || r.code) + missing + (r.remedy ? " — " + r.remedy : "");
  }

  async function actions(spec, ctx) {
    const { h, base } = ctx;
    const cfg = await request(base(), "config");
    if (!cfg.ok) return null;
    const off = cfg.writable === false;
    const id = String(spec.id);
    const notice = h("p", { class: "wr-notice", role: "status" });
    const say = (text) => { notice.textContent = text; };

    const heading = h("select", { id: "act-heading", disabled: off },
      (cfg.headings || []).map((name) => h("option", { value: name }, name)));
    const body = h("textarea", { id: "act-body", rows: 6, disabled: off });
    const saveSection = h("button", { type: "button", class: "primary", disabled: off }, "Gravar seção");
    saveSection.addEventListener("click", async () => {
      saveSection.disabled = true; say("Gravando a seção…");
      const r = await request(base(), "section", { spec: id, heading: heading.value, body: body.value });
      saveSection.disabled = off;
      say(r.ok ? "Seção gravada. Use Enviar para publicar." : refusal(r));
    });

    const note = h("input", { type: "text", id: "act-note", maxlength: 500, disabled: off });
    const saveNote = h("button", { type: "button", class: "primary", disabled: off }, "Registrar descoberta");
    saveNote.addEventListener("click", async () => {
      saveNote.disabled = true; say("Gravando a descoberta…");
      const r = await request(base(), "discovery", { spec: id, text: note.value });
      saveNote.disabled = off;
      if (r.ok) note.value = "";
      say(r.ok ? "Descoberta registrada." : refusal(r));
    });

    const stage = spec.stage || "captured";
    const approve = APPROVABLE.includes(stage)
      ? h("button", { type: "button", class: "primary", disabled: off }, "Aprovar") : null;
    if (approve) approve.addEventListener("click", async () => {
      approve.disabled = true; say("Aprovando…");
      const r = await request(base(), "approve", { spec: id });
      approve.disabled = off;
      say(r.ok ? "Aprovada por você." : refusal(r));
    });

    return h("section", { class: "wr-act", "aria-label": "Ações da spec" },
      h("h3", {}, "Ações"),
      off ? h("p", { class: "wr-off", role: "alert" }, "Somente leitura: " + (cfg.readOnlyReason || "escrita desligada neste servidor")) : null,
      h("label", { for: "act-heading" }, "Seção"), heading,
      h("label", { for: "act-body" }, "Texto da seção"), body,
      h("div", { class: "wr-actions" }, saveSection),
      h("label", { for: "act-note" }, "Descoberta"), note,
      h("div", { class: "wr-actions" }, saveNote, approve),
      notice);
  }

  window.QUIViews = window.QUIViews || {};
  window.QUIViews.detailActions = actions;
})();
