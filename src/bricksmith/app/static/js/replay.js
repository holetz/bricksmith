// The Replay tab (model): preview the alerts a run rebuilds, and rerun the job.
import { encoded } from "./address.js";
import { html, useState } from "./lib.js";
import { Block, Table, useSubmit } from "./ui.js";
import { api } from "./api.js";

const COLUMNS = ["alert_id", "severity", "state", "action", "valid_until", "message"];

export function ReplayTab({ name, onError, onInfo, reload }) {
  const [rows, setRows] = useState(null);
  const [replay] = useSubmit({
    onError,
    send: async (body) => {
      setRows(null); // an earlier preview must not answer for this one
      const path = "/api/model/replay?name=" + encoded(name)
        + (body.as_of ? "&as_of=" + encoded(body.as_of) : "");
      setRows((await api(path)).replay);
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
    ${rows ? html`<${Table} columns=${COLUMNS} rows=${rows} testid="replay-table" empty="The run would raise no alert." />` : null}
  </${Block}></div><aside class="split-side" aria-label="Rerun"><${Block} title="Rerun">
    <form class="form" onSubmit=${rerun} data-test="rerun-form">
      <p class="subtle">Judges every period again and folds the decisions waiting in the queue.</p>
      <button class="btn">Run the job</button>
    </form>
  </${Block}></aside></div>`;
}
