// The Alerts tab of an overview: the queue of every dataset or model of a monitor. It is the Alerts tab of the detail over
// the rows of all of them; what a side panel needs of one dataset is read when its alert is opened.
import { encoded } from "./address.js";
import { html, useEffect, useRef, useState } from "./lib.js";
import { AlertsTab } from "./alerts.js";
import { AlertPanel } from "./panel.js";
import { entityOf } from "./queue.js";
import { useLimited, useSeries } from "./ui.js";

// The panel of an alert with the decisions and the series of its own dataset, one instance per dataset.
function EntityPanel({ row, kind, tick, again, ...panel }) {
  const query = `/api/${kind}/%?name=${encoded(entityOf(row, kind))}`;
  const actions = useLimited(query.replace("%", "actions"), tick, "actions");
  const series = useSeries(query.replace("%", "series"), tick);
  useEffect(() => { again.current = actions.reload; return () => { again.current = null; }; });
  return html`<${AlertPanel} ...${panel} row=${row} kind=${kind} actions=${actions} series=${series} named=${true} />`;
}

export function AllAlerts({ kind, queue, nav, tick, theme, policy, policyError, onError, onDecided }) {
  const [selected, setSelected] = useState(new Set());
  const again = useRef(null);
  const rows = queue.data || [];
  const live = new Set([...selected].filter((id) => rows.some((r) => r.alert_id === id)));
  const reload = async () => { await Promise.all([queue.reload(), again.current && again.current(), onDecided && onDecided()]); };
  const open = (tab) => (row) => { location.hash = nav.href(entityOf(row, kind), tab); };
  const panel = (props) => html`<${EntityPanel} key=${entityOf(props.row, kind)} ...${props} tick=${tick} again=${again} />`;
  return html`<${AlertsTab} kind=${kind} across=${true} resource=${queue} rows=${rows} policy=${policy} policyError=${policyError} selected=${live}
    setSelected=${setSelected} reloadDecisions=${reload} onError=${onError} openSeries=${open("series")} openRuns=${open("runs")} theme=${theme} panel=${panel} />`;
}
