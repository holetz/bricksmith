// The Replay tab (model): preview the alerts a run rebuilds, and rerun the job.
import { html, useState } from "./lib.js";
import { Block, Table, useSubmit } from "./ui.js";
import { api } from "./api.js";

const COLUMNS = ["alert_id", "severity", "state", "action", "valid_until", "message"];

export function ReplayTab({ name, onError, onInfo, reload }) {
  const [rows, setRows] = useState(null);
  const [replay] = useSubmit({
    onError,
    send: async (body) => {
      const path = "/api/model/replay?name=" + encodeURIComponent(name)
        + (body.as_of ? "&as_of=" + encodeURIComponent(body.as_of) : "");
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
  return html`<${Block} title="Replay" testid="replay">
    <form class="form" onSubmit=${replay} data-test="replay-form">
      <label class="field"><span>As of</span><input name="as_of" type="date" /></label>
      <button class="btn primary">Preview the alerts a run rebuilds</button>
    </form>
    ${rows ? html`<${Table} columns=${COLUMNS} rows=${rows} testid="replay-table" empty="The run would raise no alert." />` : null}
    <h3>Rerun</h3>
    <form class="form" onSubmit=${rerun} data-test="rerun-form">
      <button class="btn">Run the job (re-judges and folds the decisions)</button>
    </form>
  </${Block}>`;
}
