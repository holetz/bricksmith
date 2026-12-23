// The model monitoring screen: the monitoring app's pages for the project's model versions.
import { html } from "/static/app/js/lib.js";
import { MonitoringScreen } from "/static/screens/monitoring.js";

export const ownsHead = true;

export default function ModelMonitoring(props) {
  return html`<${MonitoringScreen} kind="model" ...${props} />`;
}
