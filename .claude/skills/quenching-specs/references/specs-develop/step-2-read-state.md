### 2. Read the spec's STATE — not its body
Take from the step 1 payload:

- the derived stage, the section states, the records and the gate;
- `ready: {ok, missing, malformed}`, the list compose owes;
- `records.priority.complexity`, the depth last recorded; absent reads as `high`
  ([spec-driven.md](.agents/quenching/references/specs-develop/spec-driven.md) §The scale).

- `notes`, when present: the PO's replies bind this pass —
  `components_read(verb="read", path=".agents/quenching/references/specs-develop/notes.md", sections=["§Replies bind the work"])`.
- `steps`, when present: the human steps this spec waits for. The `result` of a `done` one is an input
  of this pass — a decision already taken, quoted in the section it settles, never asked again.

Section bodies load in step 3b, once the pass is known.
**Done when:** the stage, section states, ready map, records, gate, backend URL, recorded depth
and any human step's result are in hand.
