// What waits for a person: the approvals and the decisions of the specs, each with the actions its reader may take.
import { html, useState, useResource, ResourceView, PageHead, Notice, Behind, Tag } from "/static/js/kit.js";
import { read, viewHref, ConfirmApproval, NoteForm, TasksUnread } from "./detail.js";

export function DecideView({ panel, tick }) {
  const [notice, setNotice] = useState(null);
  const [asking, setAsking] = useState(null);
  const [noting, setNoting] = useState("");
  const decide = useResource(read("decide"), tick);
  const done = (n) => { setNotice(n); setNoting(""); decide.reload(); };
  return html`<${PageHead} panel=${panel} title="Decision queue" crumbs=${[{ text: "Board", href: viewHref("") }]} lead="Specs that wait for an approval or a decision." />
    <${Notice} notice=${notice} onClose=${() => setNotice(null)} />
    <${Behind} resources=${[decide]} />
    <${TasksUnread} missed=${decide.data && decide.data.tasks_unread} again=${decide.again} />
    <${ResourceView} resource=${decide} isEmpty=${(d) => !d.items.length}
      empty=${decide.data && decide.data.tasks_unread ? "No spec that was read waits for a decision."
        : decide.error ? "Nothing waited for a decision at the last read that answered." : "Nothing waits for a decision."}>${(d) => html`<div class="stack" data-test="decide-view">
      ${d.writes_off ? html`<p class="note" data-test="writes-off">${d.writes_off[0].toUpperCase() + d.writes_off.slice(1)}</p>` : null}
      <ul class="card card-flush decide-list">${d.items.map((item) => html`<li class="decide-item" data-spec=${item.spec} data-kind=${item.kind} key=${item.spec}>
        <div class="decide-row"><${Tag} tone=${item.kind === "approval" ? "accent" : "critical"}>${item.kind === "approval" ? "Approval" : "Decision"}<//>
          <code>${item.spec}</code>
          <span class="decide-text"><a class="strong-link" href=${viewHref("spec:" + item.spec)}>${item.title}</a><span class="note">${item.reason}</span></span>
          ${d.writable ? html`<span class="page-actions">
            <button type="button" class="btn" data-test="decide-note" aria-expanded=${noting === item.spec} onClick=${() => setNoting(noting === item.spec ? "" : item.spec)}>Note</button>
            ${d.can_approve && item.actions.includes("approve") ? html`<button type="button" class="btn primary" data-test="decide-approve"
              onClick=${() => setAsking(item)}>Approve</button>` : null}</span>` : null}</div>
        ${noting === item.spec ? html`<${NoteForm} spec=${item.spec} onDone=${done} />` : null}
      </li>`)}</ul>
      ${asking ? html`<${ConfirmApproval} spec=${{ id: asking.spec, title: asking.title }} onDone=${done} onClose=${() => setAsking(null)} />` : null}</div>`}<//>`;
}
