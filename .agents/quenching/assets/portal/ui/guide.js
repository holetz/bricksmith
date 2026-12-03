/* Página Guia da interface nova (#/guide e #/guide/<tela>): primeiros passos, ciclo de vida da spec,
   catálogo de comandos com busca, atalhos, solução de problemas e glossário (membro M10 do épico 732,
   decisão D11). Só leitura e offline: o texto é prosa deste script e o catálogo vem de GET /api/docs
   (as descrições das skills que o deploy instalou no projeto). Script próprio, carregado antes do ui.js,
   que chama window.QUIViews.guide(route, { h, api, base }); route.arg é a tela cuja seção abre.
   Monta o DOM só por h() e createElementNS, não escreve nada e não guarda token. */
(function () {
  "use strict";

  /* Pure: the commands whose name, flows or description contain every word of the query. */
  function filterCommands(commands, query) {
    const words = String(query || "").toLowerCase().split(/\s+/).filter(Boolean);
    if (!words.length) return commands.slice();
    return commands.filter((c) => {
      const text = [c.name, (c.flows || []).join(" "), c.description].join(" ").toLowerCase();
      return words.every((w) => text.includes(w));
    });
  }

  const STAGES = [["captured", "Capturada"], ["ready", "Pronta"], ["approved", "Aprovada"],
    ["executing", "Em execução"], ["review", "Em revisão"], ["archived", "Arquivada"]];

  /* Which section a screen's "?" opens; a screen with no section of its own opens the top. */
  const SCREEN_SECTION = { board: "board", list: "board", human: "board", epics: "board", gantt: "board",
    capture: "write", reorder: "write", push: "write", sessions: "write", chat: "write",
    modules: "modules", settings: "settings", guide: "top", spec: "board" };

  /* Every screen that shows the open project's data says how to change the project. */
  const SWITCH = " Ctrl+K (⌘K no Mac) abre o seletor para trocar de projeto.";

  const SCREENS = [
    ["board", "Quadro", "As specs em colunas por etapa. Abra uma para ler as seções, escrever uma seção, registrar uma descoberta ou aprovar." + SWITCH],
    ["list", "Ranking", "A ordem em que as specs devem ser feitas, com o motivo de cada posição." + SWITCH],
    ["human", "Decidir", "O que espera uma decisão sua: specs prontas para aprovar e perguntas abertas. O número no menu é o tamanho da fila." + SWITCH],
    ["epics", "Épicos", "Cada épico com o avanço dos seus membros." + SWITCH],
    ["gantt", "Gantt", "A agenda das specs no tempo, com o caminho crítico destacado." + SWITCH],
    ["capture", "Capturar", "Registra um problema novo como spec capturada. Só o Problema é obrigatório."],
    ["reorder", "Reordenar", "Muda a ordem do ranking e grava a nova ordem."],
    ["push", "Enviar", "Envia o store de specs ao remoto, no mesmo caminho do terminal."],
    ["sessions", "Sessões", "As sessões de agente ligadas às specs, quando o servidor as liga."],
    ["chat", "Chat", "Uma pergunta ao agente sobre o projeto, quando o servidor a liga."],
    ["modules", "Módulos", "Os módulos instalados, o plano do deploy e a confirmação. Um deploy por vez; nada é commitado."],
    ["settings", "Configuração", "Cada chave do `cq config` com o valor em vigor, e a edição nas camadas project e local, com prévia antes de gravar."],
  ];

  const STEPS = [
    ["Instale o app ou rode o portal", "O app de bandeja abre este portal numa janela; sem o app, rode `cq portal serve` no terminal e abra o endereço que ele imprime."],
    ["Escolha o projeto", "O projeto é uma pasta com o quenching instalado (`cq deploy --write`). Worktrees e slots aparecem agrupados sob o repositório principal."],
    ["Capture um problema", "Em Capturar, escreva o Problema em poucas linhas. A spec nasce capturada."],
    ["Deixe a spec pronta", "No terminal, `/quenching-specs develop <id>` completa as seções. Pronta é a etapa em que todas as seções obrigatórias existem."],
    ["Aprove", "Em Decidir, leia a spec pronta e aprove. A aprovação é a sua palavra: o app nunca aprova sozinho."],
    ["Construa e conclua", "`/quenching-specs execute <id>` e `/quenching-specs conclude <id>` fazem o resto; o quadro acompanha ao vivo."],
  ];

  const SHORTCUTS = [
    ["Ctrl+K / ⌘K", "Abre o seletor de projetos: busca por nome, caminho ou branch, os recentes primeiro, e “Adicionar pasta”. Esc fecha."],
    ["?", "Abre o guia na seção da tela atual (fora de campos de texto)."],
    ["Tab / Shift+Tab", "Percorre menu, botões e campos; o primeiro Tab oferece “Ir para o conteúdo”."],
    ["Enter / Espaço", "Aciona o botão ou o link em foco."],
    ["Esc", "Fecha o que estiver aberto no navegador, como uma caixa de confirmação."],
  ];

  const TROUBLE = [
    ["O ícone não aparece na bandeja (GNOME)", "O GNOME não mostra ícones de bandeja sem a extensão AppIndicator (“AppIndicator and KStatusNotifierItem Support”). Instale e ative a extensão; sem ela o app abre só a janela e funciona do mesmo jeito."],
    ["O Windows bloqueou o instalador (SmartScreen)", "O instalador é por usuário e não pede administrador. Se o SmartScreen avisar, escolha “Mais informações” e “Executar assim mesmo”, ou use o zip portátil, que dispensa instalação."],
    ["“Python não encontrado”", "O serviço roda com o `cq` em Python 3. No Windows, instale o Python por usuário (python.org, sem administrador) e confirme com `py -3 --version`; no Linux, `python3 --version`."],
    ["A janela abre em branco ou diz “sem conexão”", "O serviço do portal não respondeu. Feche o app pela bandeja, abra de novo; se persistir, rode `cq portal serve` no terminal e leia a mensagem."],
    ["Projeto marcado como incompatível", "A parte maior da versão instalada no projeto difere da do app. Atualize pela página Módulos: o plano mostra o salto antes de aplicar."],
    ["Uma escrita foi recusada", "O portal só escreve com o token do servidor e fora do modo somente leitura. Recarregue a página; se o servidor foi aberto com `--read-only`, reabra sem a flag."],
  ];

  const GLOSSARY = [
    ["Spec", "Um arquivo que acompanha um trabalho da captura ao arquivamento: problema, proposta, validação e tarefas."],
    ["Etapa", "Onde a spec está no ciclo: capturada, pronta, aprovada, em execução, em revisão ou arquivada. É calculada do que está gravado, nunca declarada à mão."],
    ["Épico", "Uma spec que agrupa outras (os membros) numa entrega maior."],
    ["Módulo", "Um conjunto de skills e referências que o deploy instala no projeto."],
    ["Deploy", "O comando `cq deploy`, que instala ou atualiza o quenching no projeto a partir do plano confirmado."],
    ["Store", "O ramo git `quenching`, onde as specs vivem; não há pasta `.specs/` local."],
    ["Worktree / slot", "Uma cópia de trabalho isolada em que uma spec é construída sem tocar o checkout principal."],
    ["Gate", "A verificação única do repositório; ela precisa fechar sem erros antes do merge."],
  ];

  function lifecycleDiagram(h) {
    const NS = "http://www.w3.org/2000/svg";
    const el = (tag, attrs, text) => {
      const n = document.createElementNS(NS, tag);
      for (const [k, v] of Object.entries(attrs || {})) n.setAttribute(k, String(v));
      if (text != null) n.textContent = text;
      return n;
    };
    const W = 150, GAP = 22, H = 64;
    const svg = el("svg", { class: "gd-flow", viewBox: `0 0 ${STAGES.length * (W + GAP)} ${H + 54}`, role: "img",
      "aria-label": "Ciclo de vida: capturada, pronta, aprovada, em execução, em revisão, arquivada; bloqueada pode ocorrer durante a execução" });
    STAGES.forEach(([key, label], i) => {
      const x = i * (W + GAP);
      svg.append(el("rect", { class: "gd-box stage-" + key, x, y: 0, width: W, height: H, rx: 10 }),
        el("text", { class: "gd-label", x: x + W / 2, y: H / 2 + 5, "text-anchor": "middle" }, label));
      if (i < STAGES.length - 1) svg.append(el("path", { class: "gd-arrow", d: `M${x + W + 2} ${H / 2} h${GAP - 4}` }));
    });
    const bx = 3 * (W + GAP);
    svg.append(el("rect", { class: "gd-box stage-blocked", x: bx, y: H + 18, width: W, height: 32, rx: 8 }),
      el("text", { class: "gd-label gd-inv", x: bx + W / 2, y: H + 39, "text-anchor": "middle" }, "Bloqueada"));
    return svg;
  }

  function section(h, key, title, ...body) {
    return h("section", { class: "gd-sec", id: "g-" + key, "aria-labelledby": "g-" + key + "-t" },
      h("h3", { id: "g-" + key + "-t" }, title), ...body);
  }

  async function view(route, ctx) {
    const { h, api } = ctx;
    let docs = { commands: [] };
    let docsNote = null;
    try { docs = await api("docs"); } catch (e) { docsNote = "O catálogo não pôde ser lido agora: " + (e.message || e.code); }
    const commands = docs.commands || [];

    const list = h("ul", { class: "gd-cmds" });
    const count = h("p", { class: "meta", role: "status" });
    const search = h("input", { type: "search", id: "gd-search", placeholder: "Buscar por nome, fluxo ou descrição" });
    function paint() {
      const rows = filterCommands(commands, search.value);
      list.replaceChildren(...rows.map((c) => h("li", { class: "gd-cmd" },
        h("code", {}, "/" + c.name), " ",
        (c.flows || []).map((f) => h("span", { class: "chip" }, f)),
        h("p", { class: "meta" }, c.description))));
      count.textContent = commands.length ? `${rows.length} de ${commands.length} comandos` : "";
    }
    search.addEventListener("input", paint);
    paint();

    const root = h("section", { class: "view gd", "aria-label": "Guia" },
      h("h2", { class: "view-title", id: "g-top" }, "Guia", h("span", { class: "meta" }, "offline, no seu computador")),
      h("nav", { class: "gd-toc", "aria-label": "Neste guia" },
        [["start", "Primeiros passos"], ["lifecycle", "Ciclo de vida"], ["board", "Telas"], ["catalog", "Comandos"],
          ["keys", "Atalhos"], ["trouble", "Problemas"], ["glossary", "Glossário"]].map(([k, t]) =>
          h("a", { href: "#/guide/" + k }, t))),
      section(h, "start", "Primeiros passos", h("ol", {}, STEPS.map(([t, d]) => h("li", {}, h("strong", {}, t + ". "), d)))),
      section(h, "lifecycle", "Ciclo de vida da spec", lifecycleDiagram(h),
        h("p", { class: "meta" }, "Uma spec avança da esquerda para a direita; “Bloqueada” pode ocorrer durante a execução e volta a ela quando o bloqueio sai.")),
      section(h, "board", "O que cada tela faz", h("dl", {}, SCREENS.map(([k, t, d]) =>
        h("div", { class: "gd-screen", id: "g-screen-" + k }, h("dt", {}, t), h("dd", {}, d))))),
      section(h, "write", "Telas que escrevem", h("p", {}, "Capturar, Reordenar, Enviar e as ações do detalhe escrevem no store de specs, nunca no código. O portal pede o token do servidor e recusa a escrita no modo somente leitura.")),
      section(h, "modules", "Módulos e atualização", h("p", {}, "Na página Módulos, marque os módulos, veja o plano e confirme. O app roda `cq deploy --write` só para o plano que você viu e não faz commit do que ele escreve.")),
      section(h, "settings", "Configuração", h("p", {}, "Na página Configuração, edite uma chave nas camadas project ou local: primeiro a prévia, depois a confirmação. A gravação passa pelo próprio `cq config` e o app não faz commit.")),
      section(h, "catalog", "Catálogo de comandos", h("label", { for: "gd-search" }, "Busca"), search, count,
        docsNote ? h("p", { class: "err", role: "alert" }, docsNote) : null, list),
      section(h, "keys", "Atalhos", h("dl", {}, SHORTCUTS.map(([k, d]) => h("div", { class: "gd-screen" }, h("dt", {}, h("kbd", {}, k)), h("dd", {}, d))))),
      section(h, "trouble", "Solução de problemas", h("dl", {}, TROUBLE.map(([t, d]) => h("div", { class: "gd-screen" }, h("dt", {}, t), h("dd", {}, d))))),
      section(h, "glossary", "Glossário", h("dl", {}, GLOSSARY.map(([t, d]) => h("div", { class: "gd-screen" }, h("dt", {}, t), h("dd", {}, d))))));

    /* Open the section of the screen the "?" came from, once the view is in the DOM. */
    const want = route && route.arg ? (SCREEN_SECTION[route.arg] || route.arg) : "top";
    setTimeout(() => {
      const target = document.getElementById(want === "top" ? "g-top" : "g-" + want);
      if (!target) return;
      target.classList.add("gd-on");
      if (target.scrollIntoView) target.scrollIntoView({ block: "start" });
    }, 0);
    return root;
  }

  view.filterCommands = filterCommands;
  view.screenSection = SCREEN_SECTION;
  window.QUIViews = window.QUIViews || {};
  window.QUIViews.guide = view;
})();
