// The Replay tab (model): preview the alerts a run rebuilds, and rerun the job.
import { encoded } from "./address.js";
import { html, useState } from "./lib.js";
import { Block, Table, useSubmit } from "./ui.js";
import { api } from "./api.js";

const COLUMNS = ["alert_id", "severity", "state", "action", "valid_until", "message"];

// What the preview left out, in words: it judged less than a run would.
function ReplayCut({ cut }) {
  const read = cut.partial ? `of period ${cut.since}` : `since ${cut.since}`;
  const said = cut.unjudged
    ? `The results read ${read} could not be judged: none comes from a finished run. Older periods were left out.`
    : cut.partial
      ? `Only a part of period ${cut.since} was read, and no older period. An alert may be missing.`
      : `Only the results since ${cut.since} were read: older periods were left out. An alert they would keep open may be missing.`;
  return html`<p class="hint" data-test="replay-cut">${said}</p>`;
}

// What the persistence policy could not see of one alert, when periods were left out.
function Unseen({ codes }) {
  const said = [
    codes.includes("start") ? "It may have been open before the periods read: its opening, severity and decision may differ." : "",
    codes.includes("recurrence") ? "Whether it is a recurrence could not be told." : "",
    codes.includes("trend") ? "Its trend was fitted on the periods read only." : "",
  ].filter(Boolean).join(" ");
  return said ? html`<p class="hint" data-test="replay-unseen">${said}</p>` : null;
}

const CELLS = { message: (row) => html`<div class="long-cell">${row.message}${row.unseen ? html`<${Unseen} codes=${row.unseen} />` : null}</div>` };

// With nothing to list after a cut, only what was read can be said to hold no alert.
const none = (cut) => (!cut ? "The run would raise no alert."
  : cut.unjudged ? "Nothing was judged, so whether there is an alert is not known."
  : cut.partial ? `No alert among the results read of period ${cut.since}.` : `No alert among the results read since ${cut.since}.`);

export function ReplayTab({ name, onError, onInfo, reload }) {
  const [preview, setPreview] = useState(null);
  const [replay] = useSubmit({
    onError,
    send: async (body) => {
      setPreview(null); // an earlier preview must not answer for this one
      const path = "/api/model/replay?name=" + encoded(name)
        + (body.as_of ? "&as_of=" + encoded(body.as_of) : "");
      setPreview(await api(path));
    },
  });
  const [rerun] = useSubmit({
    onError, after: reload,
    send: async () => {
      const started = (await api("/api/model/rerun", {})).rerun;
      onInfo("started run " + started.run_id + " of job " + started.job_id);
    },
  });
  return html`<div class="split" data-test="replay"><div class="split-main"><${Block} title="Replay" note="what a run would rebuild, without writing" flush=${true}>
    <div class="card-body"><form class="form" onSubmit=${replay} data-test="replay-form">
      <label class="field"><span>As of</span><input name="as_of" type="date" /></label>
      <button class="btn primary">Preview the alerts a run rebuilds</button>
    </form></div>
    ${preview && preview.cut ? html`<div class="card-foot"><${ReplayCut} cut=${preview.cut} /></div>` : null}
    ${preview ? html`<${Table} columns=${COLUMNS} rows=${preview.replay} testid="replay-table" cells=${CELLS} empty=${none(preview.cut)} />` : null}
  </${Block}></div><aside class="split-side" aria-label="Rerun"><${Block} title="Rerun">
    <form class="form" onSubmit=${rerun} data-test="rerun-form">
      <p class="subtle">Judges every period again and folds the decisions waiting in the queue.</p>
      <button class="btn">Run the job</button>
    </form>
  </${Block}></aside></div>`;
}
