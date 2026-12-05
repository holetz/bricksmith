// The "states" screen: every shared state of the portal rendered from the kit's own components, so tests and people see
// that loading, empty, error, offline, unavailable and the five state words look and read the same everywhere.
import { html, STATES, StateBadge, Loading, Empty, ErrorState, Offline } from "/static/js/kit.js";

function linkStyle() {
  if (document.getElementById("support-screen-css")) return;
  const link = document.createElement("link");
  link.id = "support-screen-css";
  link.rel = "stylesheet";
  link.href = "/static/screens/support.css";
  document.head.appendChild(link);
}

const Sample = ({ id, title, children }) => html`<section class="sample" data-sample=${id}>
  <h3>${title}</h3>${children}</section>`;

export default function States() {
  linkStyle();
  return html`<div class="support gallery" data-test="states">
    <${Sample} id="badges" title="State words: each carries a symbol and its word, never colour alone">
      <div class="badges">${STATES.map((s) => html`<${StateBadge} state=${s} />`)}</div><//>
    <${Sample} id="loading" title="Loading"><${Loading} /><//>
    <${Sample} id="empty" title="Empty"><${Empty} text="Nothing here yet." /><//>
    <${Sample} id="error" title="Error, with a retry"><${ErrorState} error="The server answered 500." retry=${() => {}} /><//>
    <${Sample} id="offline" title="Offline"><${Offline} retry=${() => {}} /><//>
    <${Sample} id="unavailable" title="Unavailable panel">
      <div class="state-view unavailable" role="status"><${StateBadge} state="unknown" /> Unavailable: no warehouse configured</div><//>
  </div>`;
}
