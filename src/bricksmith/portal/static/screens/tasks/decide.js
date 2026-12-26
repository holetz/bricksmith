// What waits for a person: the approvals and the decisions of the specs, each with the actions its reader may take. This
// list shows no text, so an approval opens the spec, where it is read.
import { html, useState, useResource, ResourceView, PageHead, Behind, Tag } from "/static/js/kit.js";
import { read, viewHref, WriteNotice, NoteForm, TasksUnread } from "./detail.js";

export function DecideView({ panel, tick }) {
  const [notice, setNotice] = useState(null);
  const [noting, setNoting] = useState("");
  const decide = useResource(read("decide"), tick);
  const done = (n) => { setNotice(n); if (n.kind === "error") return; setNoting(""); decide.reload(); };
  return html`<${PageHead} panel=${panel} title="Decision queue" crumbs=${[{ text: "Board", href: viewHref("") }]} lead="Specs that wait for an approval or a decision." />
    <${WriteNotice} notice=${notice} onClose=${() => setNotice(null)} />
    <${Behind} resources=${[decide]} />
    <${TasksUnread} missed=${decide.data && decide.data.tasks_unread} again=${decide.again} />
    <${ResourceView} resource=${decide} isEmpty=${(d) => !d.items.length}
      empty=${decide.data && decide.data.tasks_unread ? "No spec that was read waits for a decision."
        : decide.error ? "Nothing waited for a decision at the last read that answered." : "Nothing waits for a decision."}>${(d) => html`<div class="stack" data-test="decide-view">
      ${d.writes_off ? html`<p class="note" data-test="writes-off">${d.writes_off[0].toUpperCase() + d.writes_off.slice(1)}</p>` : null}
      ${d.approve_how ? html`<p class="note" data-test="approve-how">${d.approve_how} <code>${d.approve_cli}</code></p>` : null}
      <ul class="card card-flush decide-list">${d.items.map((item) => html`<li class="decide-item" data-spec=${item.spec} data-kind=${item.kind} key=${item.spec}>
        <div class="decide-row"><${Tag} tone=${item.kind === "approval" ? "accent" : "critical"}>${item.kind === "approval" ? "Approval" : "Decision"}<//>
          <code>${item.spec}</code>
          <span class="decide-text"><a class="strong-link" href=${viewHref("spec:" + item.spec)}>${item.title}</a><span class="note">${item.reason}</span></span>
          ${d.writable ? html`<span class="page-actions">
            <button type="button" class="btn" data-test="decide-note" aria-expanded=${noting === item.spec} onClick=${() => setNoting(noting === item.spec ? "" : item.spec)}>Note</button>
            ${d.can_approve && item.actions.includes("approve") ? html`<a class="btn primary" data-test="decide-approve"
              href=${viewHref("spec:" + item.spec)} aria-label=${`Read to approve #${item.spec}`}>Read to approve</a>` : null}</span>` : null}</div>
        ${noting === item.spec ? html`<${NoteForm} spec=${item.spec} onDone=${done} />` : null}
      </li>`)}</ul></div>`}<//>`;
}
