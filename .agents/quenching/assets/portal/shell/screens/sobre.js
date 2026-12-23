// A tela "Sobre": o projeto que o portal serve e o quenching que o roda (porte de bricksmith screens/about.js).
import { html, useResource, ResourceView, Page } from "/static/js/kit.js";

export default function Sobre({ panel, tick }) {
  const info = useResource(`/api/panels/${encodeURIComponent(panel.id)}/info`, tick);
  return html`<${Page} crumbs=${[{ text: "Suporte" }, { text: "Sobre" }]} title="Sobre"><section class="card" data-test="sobre">
    <${ResourceView} resource=${info}>${(data) => html`<dl class="facts">
      <dt>Projeto</dt><dd data-test="project">${data.project}</dd>
      <dt>Caminho</dt><dd><code>${data.path}</code></dd>
      <dt>Store de specs</dt><dd data-test="backend">${data.backend || "não aberto"}</dd>
      <dt>Escritas</dt><dd>${data.readOnly ? "desligadas (só leitura)" : "ligadas"}</dd>
      <dt>quenching</dt><dd data-test="version">${data.version}</dd>
      <dt>Python</dt><dd>${data.python}</dd>
    </dl>`}<//>
  </section><//>`;
}
