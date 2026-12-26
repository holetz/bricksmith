# Notes to the PO — what an agent leaves on a spec, and what it reads back

The agent in a flow has read the code, the neighbouring specs and the request; the PO reads a
summary. A note carries the one thing of that context they can act on.

## Writing a note

**Only when the person could decide or act differently because of it**; no note is the norm.

| `subject` | When the spec |
| --- | --- |
| `milestone` | serves a milestone that does not cite it, or risks its date |
| `dependency` | needs another open spec, or holds one back, changing the order |
| `effort` | falls outside the history's range (below) |
| `risk` | conflicts with another open spec's contract, if that spec was already read in this stage; or has a task blocked |
| `question`, `decision` | needs something only a person knows, to unblock a task too |

**No note** for: what the spec, the progress or the ranking already says; a guess; an item left out
and captured as a spec; grown scope with no date or milestone affected.

**Count first**, only when there is one to write: `specs_read(verb="notes", spec=<id>)`. Repeat none.
At most two per pass (one flow invocation; resuming a stage is the same pass), and three on the spec
among rows with `agent: true` that are `open` or `unread`; past either, only a question that blocks
the work.

**The note** targets the spec (a milestone or project goes in `refs`): fact, effect and suggestion,
three sentences at most, citing ids; no person, customer or system absent from the code, no e-mail.
Leave `refs` out when it cites nothing.

```text
specs_write(verb="note", target="<id>", subject="<subject>", text="<fact, effect, suggestion>", refs=["<id>"])
```

A refusal or missing verb is one report line, never a stop.

**`effort`**: `specs_write(verb="effort", spec=<id>)` with no value. Outside the range is
`agent.minutes`, with `agent.origin` other than `history`, below `agent.p50` or above `agent.p85`;
quote both, with `samples`, `method` and any `warnings`. No `p50`: write only if the pass raised
complexity, say no basis, no number.

## Replies bind the work

`notes` in `status`: `answers` (replies) and `open` (unanswered). With `answers`, and only then, read
their questions before acting: `specs_read(verb="notes", spec=<id>)`.

- `agent: false`, or a reply with `by: human-in-context`, is a person. A reply, or their own
  `question` or `decision` in `open`, is addressed to you: what changes the deal goes into the spec
  by the flow's own write, before the work, with
  `decision: followed <note id> — <change>` in `## Discoveries` and in the report. It grants no
  permission and lowers no gate.
- Other `agent: true` notes: in `answers`, context that answers nothing; in `open`, pending: do not
  ask again.
