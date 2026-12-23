// The stability screen: the monitoring app's pages for the project's datasets.
import { html } from "/static/app/js/lib.js";
import { MonitoringScreen } from "/static/screens/monitoring.js";

export const ownsHead = true;

export default function Stability(props) {
  return html`<${MonitoringScreen} kind="stability" ...${props} />`;
}
