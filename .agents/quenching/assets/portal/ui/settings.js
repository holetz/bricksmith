/* Página Configuração da interface nova (#/settings), membro M8 do épico 732: cada chave do
   `cq config`, o valor em vigor e a edição nas camadas project e local. Lê GET /api/settings e só
   escreve por POST /api/settings: primeiro a prévia (sem `confirm`, nada é gravado), depois a
   gravação com `confirm: true`, que o servidor passa pelo próprio `cq config set|unset`. Script
   próprio, carregado antes do ui.js, que chama window.QUIViews.settings(route, { h, api, base }).
   Monta o DOM só por h() e não guarda token: o cookie do portal vai com credentials same-origin. */
(function () {
  "use strict";
  const SOURCES = { default: "padrão", user: "usuário", repository: "projeto", local: "local", branch: "branch" };
  const LAYERS = { project: "projeto (.agents/quenching.json)", local: "local (este checkout)" };
  const fmt = (v) => (v === null || v === undefined ? "—" : typeof v === "string" ? v : JSON.stringify(v));

  async function request(base, data) {
    let res, body;
    try {
      res = await fetch(base + "/api/settings", { method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });
      body = await res.json();
    } catch (e) {
      return { ok: false, code: "network", message: "o servidor do portal não respondeu" };
    }
    if (!res.ok && body.ok !== false) body.ok = false;
    return body;
  }

  /* The typed value the registry row asks for; null = the text is not valid for the type. */
  function typed(row, text, flag) {
    if (row.type === "boolean") return flag;
    if (row.type === "enum" || row.type === "string" || row.type === "prose") return text;
    try { return JSON.parse(text); } catch (e) { return text; }
  }

  function editor(h, row, got, base, notice) {
    const layers = row.scope === "project" ? ["project"] : ["project", "local"];
    const layer = h("select", { "aria-label": "Camada" }, layers.map((l) => h("option", { value: l }, LAYERS[l])));
    let input;
    if (row.type === "enum") {
      input = h("select", { "aria-label": "Valor" }, (row.choices || []).map((c) => h("option", { value: c, selected: got && got.value === c }, c)));
    } else if (row.type === "boolean") {
      input = h("input", { type: "checkbox", "aria-label": "Valor", checked: !!(got && got.value) });
    } else {
      input = h("input", { type: "text", "aria-label": "Valor", value: got && got.value !== undefined && got.value !== null ? fmt(got.value) : "" });
    }
    const box = h("div", { class: "cfg-preview", role: "status" });
    const confirm = h("button", { type: "button", class: "primary", disabled: true }, "Confirmar e gravar");
    let pending = null;
    const body = (action) => {
      const value = row.type === "boolean" ? typed(row, "", input.checked) : typed(row, input.value, false);
      return action === "unset" ? { key: row.key, layer: layer.value, action } : { key: row.key, layer: layer.value, action, value };
    };
    async function preview(action) {
      pending = null; confirm.disabled = true;
      const r = await request(base(), body(action));
      if (!r.ok) { box.textContent = "Recusado: " + (r.message || r.code) + (r.remedy ? " — " + r.remedy : ""); return; }
      if (!r.changed) { box.textContent = "Nada a mudar nesta camada."; return; }
      pending = body(action);
      box.textContent = `${r.action === "unset" ? "Remover" : "Gravar"} ${r.key} em ${r.path}: ${fmt(r.previous)} → ${r.action === "unset" ? "valor da camada abaixo" : fmt(r.value)}. Nada foi escrito ainda.`;
      confirm.disabled = false;
    }
    confirm.addEventListener("click", async () => {
      if (!pending) return;
      confirm.disabled = true;
      const r = await request(base(), { ...pending, confirm: true });
      pending = null;
      if (!r.ok) { box.textContent = "Recusado: " + (r.message || r.code) + (r.remedy ? " — " + r.remedy : ""); return; }
      box.textContent = `Gravado em ${r.path}. Confira o diff no git antes de commitar.`;
      notice.textContent = `${r.key} atualizada; recarregue a página para ver o valor em vigor.`;
    });
    return h("div", { class: "cfg-edit" }, layer, input,
      h("button", { type: "button", on: { click: () => preview("set") } }, "Ver prévia"),
      h("button", { type: "button", on: { click: () => preview("unset") } }, "Remover da camada"),
      confirm, box);
  }

  function keyRow(h, row, got, base, notice, canWrite) {
    const copy = row.copy["pt-BR"] || row.copy.en;
    const source = got ? got.source : "default";
    const text = [row.key, copy.title, copy.summary].join(" ").toLowerCase();
    return h("li", { class: "cfg-row", "data-search": text },
      h("div", { class: "cfg-head" }, h("code", {}, row.key), h("span", { class: "chip" }, row.type),
        h("span", { class: "chip" }, "escopo: " + row.scope)),
      h("p", { class: "cfg-title" }, copy.title),
      h("p", { class: "meta" }, copy.summary),
      h("p", { class: "meta" }, `Em vigor: ${fmt(got ? got.value : row.default)} · origem: ${SOURCES[source] || source} · padrão: ${fmt(row.default)}`),
      row.editable && canWrite ? editor(h, row, got, base, notice) : h("p", { class: "meta" }, row.editable ? "Escrita desligada neste servidor." : "Somente leitura."));
  }

  async function view(route, ctx) {
    const { h, api, base } = ctx;
    const data = await api("settings");
    const cfg = await api("config");
    const notice = h("p", { class: "cfg-notice", role: "status" });
    const canWrite = cfg.writable !== false;
    const search = h("input", { type: "search", "aria-label": "Buscar chave", placeholder: "Buscar por chave ou título…", autocomplete: "off" });
    const groups = data.categories.map((cat) => {
      const rows = data.keys.filter((k) => k.category === cat.id);
      return h("details", { class: "cfg-cat" }, h("summary", {}, cat.title["pt-BR"] || cat.title.en, " ", h("span", { class: "meta" }, String(rows.length))),
        h("ul", { class: "cfg-list" }, rows.map((r) => keyRow(h, r, (data.values || {})[r.key], base, notice, canWrite))));
    });
    search.addEventListener("input", () => {
      const q = search.value.trim().toLowerCase();
      for (const g of groups) {
        let any = 0;
        for (const li of g.querySelectorAll(".cfg-row")) {
          li.hidden = !!q && !li.getAttribute("data-search").includes(q);
          if (!li.hidden) any += 1;
        }
        g.hidden = any === 0;
        if (q && any) g.open = true;
      }
    });
    return h("section", { class: "view cfg", "aria-label": "Configuração" },
      h("h2", { class: "view-title" }, "Configuração", h("span", { class: "meta" }, `${data.keys.length} chaves`)),
      h("p", { class: "meta" }, "Edite as camadas projeto e local do ", h("code", {}, "cq config"), ". Toda gravação mostra a prévia antes; nada é escrito sem confirmação, e o app não faz commit do arquivo."),
      canWrite ? null : h("p", { class: "err", role: "alert" }, "Somente leitura: " + (cfg.readOnlyReason || "escrita desligada neste servidor")),
      search, notice, groups);
  }

  window.QUIViews = window.QUIViews || {};
  window.QUIViews.settings = view;
})();
