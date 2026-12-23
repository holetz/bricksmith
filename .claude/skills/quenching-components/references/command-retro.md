---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*), Read, AskUserQuestion, Bash(python3:*), Bash(py:*)
---

# /quenching-components command-retro — what one session proves about the command that drove it

**Input**: `$ARGUMENTS` — optionally a session id or transcript path, and optionally the
command to analyse. Omitted → this session, and the command that opened it.

The session that ran the command holds the evidence of what it cost, what it repeated, where it
misfired and what the human had to fix. This command reads it back.

**Counting is the extractor's job, never yours.** `.agents/quenching/bin/cq components session`
reads the transcript JSONL and returns a bounded digest; you read the digest and judge it. It
resolves an explicit path or a bare session id, and step 1 always passes one. Resolve `cq` per
[align/tool-resolution.md](.agents/quenching/references/align/tool-resolution.md)
§Resolving the tool §Write the resolved path literally on every invocation, and branch on the
**exit code** — 0 read clean · 1 read with an anomaly against it · 2 refusal — never on prose.

**This command reports. It never edits a command body**, and it never claims a measured delta.

## Workflow

### 1. List what ran
Split `$ARGUMENTS` first: at most one token names a transcript (a session id or a path), and
any remainder names the command to analyse. Pass **only** the transcript token below, and
carry the rest to step 2; nothing given → pass this session's id, `$OPENCODE_SESSION_ID`, else
`$CLAUDE_CODE_SESSION_ID`, read from the shell. Neither set → say so and stop: without an id the
tool may answer with another conversation.

```text
components_read(verb="session_list", transcript=<transcript-or-session-id>)
```
Exit 2 is a refusal carrying its reason — an absent transcript, an empty one, or a non-empty
one that yielded no command. Show the reason and stop; a session that proved nothing is never
reported as a session with nothing to improve.
**Done when:** the transcript is resolved and its commands are in hand, or the refusal is shown.

### 2. Choose ONE command
One command per run keeps the output actionable by a single `/quenching-components command-new`. A command named in
`$ARGUMENTS` → take it. Otherwise one command found → take it; several → a decision sheet ([specs-develop/questions.md](.agents/quenching/references/specs-develop/questions.md) §1),
one option per command showing its `attributedRun` line range and its `toolCalls`, defaulting
to the session opener.
**Done when:** exactly one command is chosen and named back to the user.

### 3. Get its evidence
```text
components_read(verb="session_digest", transcript=<transcript-or-session-id>, command=<chosen>)
```
An unknown `--command` refuses with exit 2 and lists what the session did hold — reach step 2's
question rather than repeating the call.
Read `counts`, `tools`, `repeatedReads`, `repeatedShell`, `corrections` and `anomalies`. The
digest is bounded by construction — quotes are clipped and lists capped, and a `truncated`
block says what was dropped. Report what it says was dropped rather than implying full coverage.
**Done when:** the digest for the chosen command is in hand.

### 4. Establish what the counts are worth
`attributedRun.closed` decides how every number in this report may be spoken.

- `closed: true` → the counts are exact. State them plainly.
- `closed: false` → the command was invoked as a stage and its conductor never regained
  attribution, so its counts are an **upper bound that includes the conductor's own turns**.
  `mayIncludeTurnsFrom` names the conductor. Say so beside every number, and quote the
  `se-attribution-unclosed` anomaly rather than burying it.

`closed: false` is the common case for a conducted command.
**Done when:** each count is marked exact or upper-bound, and any anomaly is quoted.

### 5. Report the findings, in four classes
Under each heading, list what the digest evidences — and omit the heading when it evidences
nothing there, rather than padding it.

- **Performance** — `toolCalls`, the `tools` breakdown, and `repeatedReads` entries whose
  `redundant` is `true`. A `redundant: false` entry is paging through one file, which is the
  tool working; reporting it as waste is a fabricated finding.
- **Redundancy** — `repeatedShell`, and steps whose evidence shows a later turn re-establishing
  what an earlier turn already had.
- **Bugs** — `corrections` of kind `interrupt`, and turns where the run visibly worked around
  its own step. `when: "after"` means the turn landed past the attributed run, which is where
  an interrupt always lands, so treat it as evidence about this command and say that it did.
- **Unresolved problems** — `corrections` of kind `interjection`: what the human had to supply
  by hand. Kind `compaction` is the harness talking and is never a correction.

Every **counted** claim carries its number and the quoted turn behind it. Anything the digest
did not count is offered as an observation in plain words, never dressed as a figure.
**Done when:** each finding carries either a count with its quoted turn, or no number at all.

### 6. Classify each finding by the layer that caused it, and hand it to that layer's owner
Name ONE layer per finding — the one whose fix closes the failure — and end the finding with the
command that owns it, phrased so it can be run as-is:

| Layer that caused the failure | Owner |
| --- | --- |
| Vague task or spec | `/quenching-specs develop` |
| Missing context or a contract of the target repo | `/quenching-knowledge add` |
| Environment or toolchain | the toolchain (`/quenching-align`) |
| Verification: no proof, or a weak `verify:` line | the proof, or the task's `verify:` line (`/quenching-specs develop`) |
| State lost between sessions | `/quenching-specs handoff` |
| The command body itself (wording, order, a missing gate) | `/quenching-components command-new` |

A finding that fits two layers is filed under the one that closes it; a human correction is never
sent to the command body when an upstream layer caused it. A finding handed to a command body names
the fix in this order, and stops at the first that closes it: correct the code, edit the existing
rule, raise the flow's or agent's effort when the work came out shallow, and only then add a line.
**Done when:** each finding names its layer and the one command that closes it.

### 7. Self-check
Confirm the report matches what ran: the transcript and command analysed are named, the
evidence arm is stated (`.agents/quenching/bin/cq components session` on the transcript); if the transcript is unreachable,
the refusal is the complete result and there is no in-context counting fallback. Every count is
marked exact or upper-bound, and no command body was edited. State the `.agents/quenching/bin/cq components session` exit code.
**Done when:** the report names its source, its arm, and its exit code, and the surface is
unchanged.

## Invariants

- Take every count from `.agents/quenching/bin/cq components session`. Never count tool calls by recalling the session, and
  never state a number the digest did not produce.
- Speak an unclosed command's counts as an upper bound, always naming the conductor whose
  turns they may include.
- Report a refusal with its reason. An empty run is never presented as a clean one.
- Editing a command body is `/quenching-components command-new`'s, and a measured with/without delta is `/quenching-components command-eval`'s.
