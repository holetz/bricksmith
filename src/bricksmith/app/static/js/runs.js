// The Runs tab: the run history of the entity.
import { html } from "./lib.js";
import { Block, Table, Value, ok } from "./ui.js";
import { finite } from "./format.js";

const COLUMNS = ["started_at", "status", "gate", "latest_period", "red", "yellow", "message"];
// The warehouse answers a count as text, and a run that judged nothing has none: neither "0" nor a dash is a red one.
const count = (color) => (r) => html`<${Value} value=${r[color]} light=${finite(r[color]) ? (Number(r[color]) > 0 ? color : "green") : ""} />`;
const CELLS = { red: count("red"), yellow: count("yellow") };

export function RunsTab({ resource }) {
  return html`<${Block} title="Run history" note="newest first" flush=${true} resource=${resource} testid="runs">
    <${Table} columns=${COLUMNS} rows=${resource.data || []} cells=${CELLS} testid="runs-table" empty=${ok(resource) ? "No run yet." : "The runs could not be read."} />
  </${Block}>`;
}
