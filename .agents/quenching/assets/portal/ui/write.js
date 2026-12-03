/* Páginas de escrita da interface nova: Capturar (#/capture), Reordenar (#/reorder) e Enviar (#/push),
   membro M7 do épico 732. Cada uma chama o verbo do CLI que o portal já expõe — POST /api/capture,
   /api/reorder e /api/push — com o cookie do portal (credentials same-origin) e sem guardar token.
   Script próprio, carregado antes do ui.js, que registra window.QUIViews.{capture,reorder,push}.
   Monta o DOM só por h(). Uma recusa do servidor (ok:false) é mostrada com code, message e remedy:
   o push nunca manda `drop`, então uma gravação velha aparece como conflito em vez de ser descartada. */
(function () {
  "use strict";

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
    return "Recusado: " + (r.message || r.code) + (r.remedy ? " — " + r.remedy : "");
  }

  /* The write pages say why they are off, instead of failing on the first click. */
  function readOnlyNotice(h, cfg) {
    return cfg && cfg.writable === false
      ? h("p", { class: "wr-off", role: "alert" }, "Somente leitura: " + (cfg.readOnlyReason || "escrita desligada neste servidor"))
      : null;
  }

  async function capture(route, ctx) {
    const { h, base } = ctx;
    const cfg = await request(base(), "config");
    const off = cfg.writable === false;
    const notice = h("p", { class: "wr-notice", role: "status" });
    const title = h("input", { type: "text", id: "cap-title", required: true, maxlength: 200, disabled: off });
    const problem = h("textarea", { id: "cap-problem", required: true, rows: 6, disabled: off });
    const size = h("select", { id: "cap-size", disabled: off },
      [["", "tamanho a definir"], ["low", "low"], ["medium", "medium"], ["high", "high"], ["xhigh", "xhigh"]]
        .map(([v, t]) => h("option", { value: v }, t)));
    const send = h("button", { type: "submit", class: "primary", disabled: off }, "Capturar");
    const form = h("form", { class: "wr-form", on: { submit: async (ev) => {
      ev.preventDefault();
      send.disabled = true;
      notice.textContent = "Gravando…";
      const body = { title: title.value, problem: problem.value };
      if (size.value) body.complexity = size.value;
      const r = await request(base(), "capture", body);
      send.disabled = off;
      if (r.ok) {
        notice.textContent = "Spec capturada" + (r.id ? " (#" + r.id + ")" : "") + ". Use Enviar para publicar.";
        title.value = ""; problem.value = "";
        return;
      }
      notice.textContent = refusal(r);
    } } },
      h("label", { for: "cap-title" }, "Título"), title,
      h("label", { for: "cap-problem" }, "Problema"), problem,
      h("label", { for: "cap-size" }, "Tamanho"), size,
      h("div", { class: "wr-actions" }, send), notice);
    return h("section", { class: "view wr", "aria-label": "Capturar" },
      h("h2", { class: "view-title" }, "Capturar"),
      readOnlyNotice(h, cfg),
      h("p", { class: "meta" }, "Registra uma spec só com o ", h("code", {}, "## Problem"), ", como ", h("code", {}, "cq specs new"), "."),
      form);
  }

  async function reorder(route, ctx) {
    const { h, api, base } = ctx;
    const [cfg, data] = await Promise.all([request(base(), "config"), api("specs")]);
    const off = cfg.writable === false;
    let rows = data.specs.filter((s) => s.rank != null).sort((a, b) => a.rank - b.rank)
      .map((s) => ({ id: String(s.id), title: s.title }));
    const original = rows.map((r) => r.id).join(",");
    const list = h("ol", { class: "wr-rank" });
    const notice = h("p", { class: "wr-notice", role: "status" });
    const save = h("button", { type: "button", class: "primary", disabled: true }, "Salvar ordem");

    function move(i, d) {
      const j = i + d;
      if (j < 0 || j >= rows.length) return;
      [rows[i], rows[j]] = [rows[j], rows[i]];
      paint(j);
    }
    function paint(focus) {
      list.replaceChildren(...rows.map((r, i) => h("li", { class: "wr-row" },
        h("span", { class: "wr-title" }, "#" + r.id + " " + r.title),
        h("button", { type: "button", class: "ghost", disabled: off || i === 0, "aria-label": "Subir #" + r.id, on: { click: () => move(i, -1) } }, "↑"),
        h("button", { type: "button", class: "ghost", disabled: off || i === rows.length - 1, "aria-label": "Descer #" + r.id, on: { click: () => move(i, 1) } }, "↓"))));
      save.disabled = off || rows.map((r) => r.id).join(",") === original;
      if (focus != null) {
        const target = list.children[focus] && list.children[focus].querySelector("button:not(:disabled)");
        if (target) target.focus();
      }
    }
    save.addEventListener("click", async () => {
      save.disabled = true;
      notice.textContent = "Gravando a ordem…";
      const r = await request(base(), "reorder", { order: rows.map((x) => x.id) });
      if (r.ok) {
        notice.textContent = r.written ? r.written + " spec(s) com nível novo. Use Enviar para publicar." : "A ordem já estava gravada.";
        return;
      }
      notice.textContent = refusal(r);
      save.disabled = off;
    });
    paint();
    return h("section", { class: "view wr", "aria-label": "Reordenar" },
      h("h2", { class: "view-title" }, "Reordenar", h("span", { class: "meta" }, rows.length + " specs abertas")),
      readOnlyNotice(h, cfg),
      rows.length ? list : h("p", { class: "empty" }, "Nenhuma spec aberta no ranking."),
      h("div", { class: "wr-actions" }, save), notice);
  }

  async function push(route, ctx) {
    const { h, api, base } = ctx;
    const [cfg, data] = await Promise.all([request(base(), "config"), api("specs")]);
    const off = cfg.writable === false;
    const pending = data.pending || { count: 0, specs: [] };
    const notice = h("p", { class: "wr-notice", role: "status" });
    const send = h("button", { type: "button", class: "primary", disabled: off || !pending.count }, "Enviar");
    send.addEventListener("click", async () => {
      send.disabled = true;
      notice.textContent = "Enviando…";
      const r = await request(base(), "push", {});
      if (r.ok) {
        notice.textContent = "Enviado.";
        return;
      }
      notice.textContent = refusal(r);
      send.disabled = off;
    });
    return h("section", { class: "view wr", "aria-label": "Enviar" },
      h("h2", { class: "view-title" }, "Enviar", h("span", { class: "meta" }, pending.count + " gravação(ões) pendente(s)")),
      readOnlyNotice(h, cfg),
      pending.error ? h("p", { class: "wr-off", role: "alert" }, pending.error) : null,
      pending.count
        ? h("ul", { class: "wr-pending" }, (pending.specs || []).map((s) => h("li", {}, h("code", {}, String(s)))))
        : h("p", { class: "empty" }, "Nada pendente: o que foi gravado já foi publicado."),
      h("p", { class: "meta" }, "Publica as gravações locais do store de specs, como ", h("code", {}, "cq specs push"),
        ". Se o remoto mudou, o servidor recusa e mostra o conflito; descartar fica no terminal."),
      h("div", { class: "wr-actions" }, send), notice);
  }

  window.QUIViews = window.QUIViews || {};
  window.QUIViews.capture = capture;
  window.QUIViews.reorder = reorder;
  window.QUIViews.push = push;
})();
