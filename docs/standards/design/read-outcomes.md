---
type: standard
title: Read outcomes
description: The four outcomes of a read (read, empty, partial, failed), what a screen may say for each, and where the words come from
resource: "src/bricksmith/portal/**"
tags: [design, portal, states, errors]
audience: both
authority: current
maintainer: project
timestamp: "2026-12-24T12:02:35-03:00"
---

# Read outcomes

A person decides from what a screen says. A wrong "all clear" is worse than no screen, so every figure, state word and
empty message says what the read behind it proved, and no more.

## The four outcomes

| Outcome | What happened | What the screen says |
| --- | --- | --- |
| Read | the whole source answered | the figure or the state |
| Empty | the whole source answered and holds nothing | "none", in the words of the thing: *No runs yet.* |
| Partial | some of it answered: a source failed, a list was cut, a row was unreadable | what was read, that it is not all, and what is missing |
| Failed | nothing answered | that it could not be read, and the reason |

## Rules

- **A failed or partial read never says "none", "all clear" or `ok`.** That holds for the figure, the state word, the
  empty message, the count on a badge and the name a screen reader hears.
- **What was read stays on screen.** One source that fails removes only its own part, and the screen names it.
- **A partial count is a floor.** Write *at least 3*, and `3+` on a badge, also while a panel still loads. A floor of zero proves nothing, so leave the figure out: a dash and
  why.
- **A notice is not a thing that waits.** An item that says something was not read is listed, marked *not read*, and is in
  no count. With only such notices a count is `?`, said in words to a screen reader, never a number.
- **A partial read keeps a bad state it proved.** A failure that was read is `attention` or `critical` whatever else is
  missing. With nothing bad in what was read, the state is `unknown`, or `running` when something runs.
- **"Not set up" is not a failure.** A panel with no profile or no warehouse was never asked: it is `unknown` with what to
  set, and it is not listed among the reads that failed. It does not change the state of the whole: the tray lists it as
  *not set up*, in neutral. A panel somebody did set up, with a wrong value, is not known. With no panel set up the tray
  says *nothing is set up*, never *all clear*.
- **A panel that needs no configuration does not count until the project gives it something to read.** With every source
  read and nothing of this project in them, it says so (*no run yet*, *no session yet*) and is out of the state of the
  whole like a panel that is not set up; a source or an entry that could not be read keeps it not known.
- **A text cut for a reader carries a mark of the cut**, whether the reader is a person or a model.
- **"Read again" reads the source.** A press by a person goes past every cache on the way, the portal's and the panel's
  own, once per press; the periodic refresh may use them. The billing figures are the one exception: a press outside
  Costs does not renew them, because billing statements start only from Costs. A screen calls the `again` of its
  resource and keeps no mark of its own for a fresh read.
- **Two places that say the same thing take it from one function.** The bell, its badge, Home and its footer use
  `whatWaits`; two of them that count alone will disagree the day a read fails.
- **Every surface has a look for "not known".** It is never the look of all clear, in the tray as in the page.
- **A partial answer is not cached.** A panel returns it as `bricksmith.portal.panel.Partial`, so the next read asks the
  source again instead of repeating the gap.

## Where the words come from

- A panel answers with an exception, never with an empty list, when it could not read. `Registry` turns the exception into
  `Summary(unread=True)` and into the `unread` list of `/api/inbox`.
- A panel whose count may be missing items sets `Summary(partial=True)`: the count is a floor wherever it shows.
- `Panel.available` says why a panel is not set up, and the registry sets `Summary(unset=True)`. A reason that is a
  `WrongSetting` makes it `unread` instead. A missing setting is not set up and a wrong one is not known: check every
  value that is declared before you name the first one that is missing, so a wrong value is never hidden. A panel that
  needs no configuration returns `Summary(unset=True)` itself, with a text and no `reason`, so its screen stays open.
- **No screen, API answer or log repeats the text of an error the package did not write.** A workspace, git, a launcher, a
  file read or a provider can quote an address with its password, a token, a statement or a path. Say fixed words, plus the
  type of the error or a code in the shape the source documents. This holds for the text of the error's cause too.

  | What failed | What to say | From |
  | --- | --- | --- |
  | A panel's summary or inbox | a mapped reason, else the type | `bricksmith.portal.reasons.short_reason` |
  | A read of the specs | the code of the refusal | `bricksmith.portal.work.refusals.refuse_read` |
  | A write of the specs | the code and the launcher's message, redacted: it says what to change | `refuse_write` in the same module |
  | A statement of the monitors | a mapped reason; `StatementError` marks the error whose text is the warehouse's | `bricksmith.monitor.operations.read_failure` |
  | A call to an AI provider | a mapped reason, the type, the key to check when a setting explains it (`error.setting`) and the command that shows the cause | `bricksmith.portal.reasons.provider_reason` |

- **A text that leaves the server names the setting, never its value.** A password or a token lands in the wrong key by
  mistake, and a reason reaches Home, the bell, the tray and the assistant. Name the key and the form it expects:
  *[portal.monitoring] scope must be catalog.schema*. The person opens the file and sees the value.
  - An item of a list is told by its place (*entry 2 of [portal.bi] dashboards*), and so is a name its source did not
    confirm. Names of keys and tables, a closed list of words and a line number may stay.
  - A value a screen shows on purpose, such as a dimension or a scope, goes through `bricksmith.portal.shown.clean`. The
    profile shows only when this machine has it.
  - The text of `bricksmith.toml` goes only to a caller who may save it. Others get it cleaned, with a line that says so.
  - A read made for a language model (`ctx.extras["for_model"]`) leaves out that text and any diff of it, whatever the
    role. Mark the element that shows them `data-private`, so the assistant does not take them from the screen either.
- **The log keeps the types and the frames.** Write `bricksmith.failures.trail(error)`, never the error, `traceback` or
  `exc_info`: it names every error of the chain with file, line and function, and no text. The person who needs the text runs
  the command that reads the same source: a command prints it to the one who ran it.
- A run's own record (its message, its failed views) keeps the text of its error, through `redact_text`: the owner of the
  job reads it to repair the job.
- A text written by the source and shown on purpose is masked with `redact_text`, whole: a run's state message, the
  error of a Genie message, the records of the Databricks SDK's logger under a server (`bricksmith.sdk_log`).
- **A helper shared with a command quotes the error only for the command.** The portal calls `diagnose_run` with
  `quote_errors=False`, so a task output that could not be read is named by the type of the error.
- A text the package writes itself, such as the field a write got wrong, is shown as it is.
- A screen takes the states from the kit: `ResourceView` tells failed from empty, `Unread` names the sources that did not
  answer, `Behind` says that the last read failed under older data, and `atLeast` writes a floor
  ([Portal screens](../../how-to/portal-screens.md#states)).

## Before and after

```js
// before: a source that failed reads as no session
isEmpty=${(d) => d.sessions.length === 0} empty="No agent sessions found for this project."
```

```js
// after: empty only when every source answered
isEmpty=${(d) => !d.sessions.length && !d.unread.length && !d.skipped} empty="No agent sessions found for this project."
```

A test proves each outcome a screen can reach: make the read empty, partial and failed, and assert on the words.
