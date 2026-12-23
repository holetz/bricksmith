### 4. Compose
Skip where the spec is already `ready`. Otherwise load the mechanics every stage shares, before the
first question:

```text
components_read(verb="read", path=".agents/quenching/references/specs-develop/questions.md", sections=["§The four shared mechanics", "§Gathering the evidence"])
```

Follow §Compose. The track decides who answers:

- **Simple track and declared autonomy:** answer every item from evidence and ask nothing. Record an
  answer that rests on an assumption under `### Assumptions` in `## Design`, one line naming the
  section that depends on it. Park what no evidence answers as an `## Open Decisions` line with how
  it will be decided.
- **Complex track:** draft the same answers first, then ask the human about the draft, one round at a
  time, on the decision sheet of §The four shared mechanics §1. The recommendation and its reasoning
  go inside the question, as option A. A sub-agent without a question tool returns `STATE: blocked`
  with `NOTE: needs-human:` carrying the sheet.

Ask, and draft, what is **specific to this spec**. A question or an answer that would read the same
against any spec is a default, not evidence: drop the question and park the answer.

For each task, also settle `[P]`, `files:`, `pattern:` and **which tests does this task touch?** A
test whose diff the task produces goes in its `files:`
([artifacts.md](.agents/quenching/references/specs-develop/artifacts.md) §Execution metadata): left
out, the verifier fails the branch for scope.

Keep a running list of `(question or drafted answer, its source, target section)`.
**Done when:** the ready set is closed in the draft, or the user called it.
