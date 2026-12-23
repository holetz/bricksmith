// The Runs tab: the run history of the entity.
import { html } from "./lib.js";
import { Block, Table, Value } from "./ui.js";

const COLUMNS = ["started_at", "status", "gate", "latest_period", "red", "yellow", "message"];
const CELLS = {
  red: (r) => html`<${Value} value=${r.red} light=${r.red ? "red" : "green"} />`,
  yellow: (r) => html`<${Value} value=${r.yellow} light=${r.yellow ? "yellow" : "green"} />`,
};

export function RunsTab({ resource }) {
  return html`<${Block} title="Run history" note="newest first" flush=${true} resource=${resource} testid="runs">
    <${Table} columns=${COLUMNS} rows=${resource.data || []} cells=${CELLS} testid="runs-table" empty="No run yet." />
  </${Block}>`;
}
