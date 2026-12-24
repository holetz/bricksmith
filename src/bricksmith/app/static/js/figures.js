// The key figures of an overview: one row of cards, each with one short line, and what that line leaves out under the row.
// Two of them come from a read of their own: how long alerts wait for a first decision, and the periods behind schedule.
// Each one says what its read proved: a figure, why there is none, or why it could not be read.
import { html } from "./lib.js";
import { Kpi, ok, said, useResource } from "./ui.js";
import { atLeast, plural } from "./format.js";

// `{ value, unit, about }` of the response time read by /response: `unit` is the short line, `about` what is behind it.
export function responseSays(found) {
  if (!found.started) return { value: "—", unit: "after the next run", about: "The next run starts to keep the date an alert is first seen." };
  const span = `in the last ${found.window_days} days`;
  const undated = found.undated ? ` ${found.undated} more ${found.undated === 1 ? "has" : "have"} no known first date and ${found.undated === 1 ? "is" : "are"} left out.` : "";
  if (found.days !== null) {
    return { value: found.days, unit: `${found.days === 1 ? "day" : "days"}, median of ${found.alerts} alerts`,
      about: `The median wait from the run that first saw an alert to its first decision, over the ${found.alerts} alerts first decided on ${span}.${undated}` };
  }
  if (found.alerts) {
    return { value: "—", unit: `${plural(found.alerts, "alert")}, it needs ${found.minimum}`,
      about: `${plural(found.alerts, "alert")} first decided on ${span}; a median needs ${found.minimum}.${undated}` };
  }
  if (found.undated) return { value: "—", unit: "no known first date", about: `${plural(found.undated, "alert")} first decided on ${span}, with no known first date.` };
  return { value: "—", unit: `none decided in ${found.window_days} days`, about: `No alert was first decided on ${span}.` };
}

const NAMED = 8; // the datasets the text names; the detail of each one has its own gaps

// `{ value, unit, tone, about }` of the periods read by /behind.
export function behindSays(found) {
  if (!found.started) return { value: "—", unit: "after the next run", about: "Known after the next run of each dataset." };
  const none = found.undeclared ? `${plural(found.undeclared, "dataset declares", "datasets declare")} no cadence.` : "";
  const later = found.unknown ? `${plural(found.unknown, "dataset")} known only after the next run.` : "";
  if (!found.declared) {
    return { value: "—", unit: found.unknown ? "after the next run" : found.undeclared ? "no cadence declared" : "no dataset has run",
      about: [none, later].filter(Boolean).join(" ") || "No dataset has run." };
  }
  const late = found.late.slice(0, NAMED).map((d) => `${d.name} (${d.periods})`).join(", ");
  const more = found.late.length > NAMED ? ` and ${plural(found.late.length - NAMED, "dataset")} more` : "";
  return {
    value: atLeast(found.periods, found.unknown > 0), tone: found.periods ? "yellow" : "",
    unit: found.periods ? `in ${plural(found.late.length, "dataset")}` : found.unknown ? "after the next run" : `${plural(found.declared, "dataset")} on time`,
    about: [`The periods late or missing in the last run of ${found.declared === 1 ? "the 1 dataset" : `each of the ${found.declared} datasets`} with a cadence.`,
      late && `Behind: ${late}${more}.`, "Each run looks back max_periods periods (36 by default), so a longer gap counts only up to there.", none, later]
      .filter(Boolean).join(" "),
  };
}

function useFigure(path, tick, pick, name, says, testid) {
  const read = useResource(path, tick, pick);
  const shown = ok(read) ? says(read.data) : { value: said(read, ""), unit: read.error ? "the reason is below" : "" };
  return { ...shown, label: name, testid, error: read.error };
}
export const useResponseTime = (kind, tick) =>
  useFigure(`/api/${kind}/response`, tick, (r) => r.response, "Time to first decision", responseSays, "response-time");
export const usePeriodsBehind = (tick) =>
  useFigure("/api/stability/behind", tick, (r) => r.behind, "Periods behind schedule", behindSays, "periods-behind");

// The row of an overview. The reason a figure was not read is in sight; what a figure counts is one press away.
export function Figures({ cards }) {
  const about = cards.filter((c) => c.about);
  return html`<div class="figures" data-test="figures">
    <div class=${"kpi-row of-" + cards.length}>${cards.map((c) => html`<${Kpi} key=${c.label} label=${c.label} value=${c.value} unit=${c.unit} tone=${c.tone} testid=${c.testid} />`)}</div>
    ${cards.filter((c) => c.error).map((c) => html`<p class="block-error" role="status" key=${"error " + c.label} data-test=${c.testid + "-error"}>${c.label}: ${c.error}</p>`)}
    ${about.length ? html`<details class="figures-about" key="about" data-test="figures-about"><summary>What these figures count</summary>
      ${about.map((c) => html`<p key=${c.label} data-test=${c.testid + "-about"}><strong>${c.label}.</strong> ${c.about}</p>`)}</details>` : null}</div>`;
}
