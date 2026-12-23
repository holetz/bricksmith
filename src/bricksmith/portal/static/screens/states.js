// The "states" screen: every shared state of the portal rendered from the kit's own components, so tests and people see
// that loading, empty, error, offline, unavailable and the five state words look and read the same everywhere.
import { html, STATES, StateBadge, Loading, Empty, ErrorState, Offline, stylesheet } from "/static/js/kit.js";

await stylesheet("/static/screens/states.css");

const Sample = ({ id, title, children }) => html`<section class="sample" data-sample=${id}>
  <h3>${title}</h3>${children}</section>`;

export default function States() {
  return html`<div class="states" data-test="states">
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
