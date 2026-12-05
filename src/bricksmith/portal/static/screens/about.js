// The "about" screen: the project the portal serves and the bricksmith that runs it.
import { html, useResource, ResourceView } from "/static/js/kit.js";

export default function About({ panel, tick }) {
  const info = useResource(`/api/panels/${encodeURIComponent(panel.id)}/info`, tick);
  return html`<section class="card" data-test="about">
    <${ResourceView} resource=${info}>${(data) => html`<dl class="facts">
      <dt>Project</dt><dd data-test="project">${data.project}</dd>
      <dt>Path</dt><dd><code>${data.path}</code></dd>
      <dt>Project file</dt><dd>${data.configured ? "bricksmith.toml found" : "no bricksmith.toml (defaults apply)"}</dd>
      <dt>bricksmith</dt><dd data-test="version">${data.version}</dd>
      <dt>Python</dt><dd>${data.python}</dd>
    </dl>`}<//>
  </section>`;
}
