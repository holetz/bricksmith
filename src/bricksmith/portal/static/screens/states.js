// The "states" screen: every shared state of the portal rendered from the kit's own components, so tests and people see
// that loading, empty, refusals and the five state words look and read the same everywhere. Each names what happened
// and what to do about it.
import {
  html, STATES, StateBadge, StateView, Loading, Empty, ErrorState, Offline, ApiError, PageHead, Card, stylesheet,
} from "/static/js/kit.js";

await stylesheet("/static/screens/states.css");

export const ownsHead = true;

// `quiet` hides the card's own heading from sight where the component already shows its kicker.
const Sample = ({ id, title, quiet, children }) => html`<${Card} class="card sample" data-sample=${id}>
  <h2 class=${quiet ? "sr-only" : "kicker"}>${title}</h2>${children}<//>`;

const retry = () => {};

export default function States({ panel, view }) {
  return html`<${PageHead} panel=${panel} view=${view} title="System states"
      lead="How a screen behaves when data, the server or a permission is missing. Every message names the problem and the remedy." />
    <div class="states" data-test="states">
      <${Sample} id="loading" title="Loading"><${Loading} /><p class="sample-note">Each block of a screen loads on its own, with its own skeleton.</p><//>
      <${Sample} id="empty" title="Nothing waits for you">
        <${Empty} done title="The review queue is empty" text="Every item was handled. New ones appear here on the next refresh." /><//>
      <${Sample} id="offline" title="Offline" quiet><${Offline} retry=${retry} /><//>
      <${Sample} id="forbidden" title="Not allowed" quiet>
        <${ErrorState} error=${new ApiError("Releasing a run needs the operator role; you hold viewer.", 403)} /><//>
      <${Sample} id="conflict" title="Conflict" quiet>
        <${ErrorState} error=${new ApiError("The file was saved by someone else after you opened it.", 409)} retry=${retry} /><//>
      <${Sample} id="unavailable" title="Unavailable panel">
        <${StateView} role="status" title="This panel has no source" text="Unavailable: no warehouse configured"
          remedy="Set [portal] warehouse in bricksmith.toml and restart the portal." /><//>
      <${Sample} id="error" title="Error, with a retry" quiet><${ErrorState} error="The server answered 500." retry=${retry} /><//>
      <${Sample} id="badges" title="State words">
        <div class="badges">${STATES.map((s) => html`<${StateBadge} key=${s} state=${s} />`)}</div>
        <p class="sample-note">Each carries a symbol and its word, never colour alone.</p><//>
    </div>`;
}
