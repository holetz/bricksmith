// The Runs tab: the run history of the entity.
import { html } from "./lib.js";
import { Block, Table } from "./ui.js";

const COLUMNS = ["started_at", "status", "gate", "latest_period", "red", "yellow", "message"];

export function RunsTab({ resource }) {
  return html`<${Block} title="Run history" resource=${resource} testid="runs">
    <${Table} columns=${COLUMNS} rows=${resource.data || []} testid="runs-table" empty="No run yet." />
  </${Block}>`;
}
