// The two figures of an overview that come from a read of their own: how long alerts wait for a first decision, and the
// periods behind schedule. Each one says what its read proved: a figure, why there is none, or why it could not be read.
import { html } from "./lib.js";
import { Kpi, ok, said, useResource } from "./ui.js";
import { atLeast, plural } from "./format.js";

// `{ value, unit }` of the response time read by /response.
export function responseSays(found) {
  if (!found.started) return { value: "—", unit: "The next run starts to keep the date an alert is first seen." };
  const span = `in ${found.window_days} days`;
  const undated = found.undated ? `; ${found.undated} more ${found.undated === 1 ? "has" : "have"} no known first date` : "";
  if (found.days !== null) return { value: found.days, unit: `${found.days === 1 ? "day" : "days"}, median of ${found.alerts} alerts ${span}${undated}` };
  if (found.alerts) return { value: "—", unit: `${plural(found.alerts, "alert")} decided ${span}, a median needs ${found.minimum}${undated}` };
  return { value: "—", unit: found.undated ? `${plural(found.undated, "alert")} decided ${span}, with no known first date` : `no alert was decided ${span}` };
}

// `{ value, unit, tone }` of the periods read by /behind; the dataset names go in the title.
export function behindSays(found) {
  if (!found.started) return { value: "—", unit: "Known after the next run of each dataset." };
  const none = found.undeclared ? `${plural(found.undeclared, "dataset declares", "datasets declare")} no cadence` : "";
  const later = found.unknown ? `${plural(found.unknown, "dataset")} known after the next run` : "";
  const rest = [none, later].filter(Boolean).join("; ");
  if (!found.declared) return { value: "—", unit: rest || "no dataset has run" };
  const where = found.periods ? `in ${plural(found.late.length, "dataset")}` : `in ${plural(found.declared, "dataset")} with a cadence`;
  return {
    value: atLeast(found.periods, found.unknown > 0), tone: found.periods ? "yellow" : "",
    unit: [`${where}, as of the last run`, rest].filter(Boolean).join("; "),
    title: found.late.map((d) => `${d.name}: ${d.periods}`).join("\n"),
  };
}

function Figure({ label, read, says, testid }) {
  const shown = ok(read) ? says(read.data) : { value: said(read, ""), unit: read.error };
  return html`<${Kpi} label=${label} testid=${testid} ...${shown} />`;
}

export function ResponseTime({ kind, tick }) {
  const read = useResource(`/api/${kind}/response`, tick, (r) => r.response);
  return html`<${Figure} label="Time to first decision" read=${read} says=${responseSays} testid="response-time" />`;
}

export function PeriodsBehind({ tick }) {
  const read = useResource("/api/stability/behind", tick, (r) => r.behind);
  return html`<${Figure} label="Periods behind schedule" read=${read} says=${behindSays} testid="periods-behind" />`;
}
