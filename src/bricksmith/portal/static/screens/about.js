// The "about" screen: the project the portal serves and the bricksmith that runs it.
import { html, useResource, ResourceView, Card, Facts, stylesheet } from "/static/js/kit.js";

await stylesheet("/static/screens/about.css");

export default function About({ panel, tick }) {
  const info = useResource(`/api/panels/${encodeURIComponent(panel.id)}/info`, tick);
  return html`<${Card} title="Project and runtime" class="card about" data-test="about">
    <${ResourceView} resource=${info}>${(data) => html`<${Facts} items=${[
      ["Project", data.project, { "data-test": "project" }],
      ["Path", html`<code>${data.path}</code>`],
      ["Project file", data.configured ? "bricksmith.toml found" : "no bricksmith.toml (defaults apply)"],
      ["bricksmith", data.version, { "data-test": "version" }],
      ["Python", data.python],
    ]} />`}<//>
  <//>`;
}
