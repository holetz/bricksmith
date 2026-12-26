---
type: how-to
title: "Project portal"
description: "How to serve the project portal locally or as a Databricks App, read its one-line desktop handshake, configure it from bricksmith.toml and add a panel of your own."
resource: "src/bricksmith/portal/**"
timestamp: "2026-12-26T10:00:00-03:00"
audience: both
authority: current
---

# Project portal

`bricksmith portal` serves one web shell over a project's fronts. Each front is a **panel**: a plain Python object
that declares its place in the navigation, summarizes its state in one word, lists what waits for a person and answers
named reads. The shell draws a graphite frame: the side navigation by section, with the connection and the age of the
last read at its foot, and the top bar with the Ctrl+K (Cmd+K) search, the notices, help, the light or dark theme and
the account button.
Routes are `#/<panel>/<view>`; each panel brings its own screen module, drawn in the content panel. It needs
the `portal` extra (`pip install 'bricksmith[portal]'`: FastAPI, uvicorn and the SDK); the root import stays light.
[Decision 0029](../decisions/0029-project-portal-panels-and-local-handshake.md) explains the choices.

## Serve it locally

```bash
bricksmith portal serve --project .          # prints the port and a one-use link
bricksmith portal open --project .           # the same, and opens the link in the browser
bricksmith portal panels --project . --json  # every panel's summary, without a server
```

A local portal listens on loopback only (`127.0.0.1`, `::1` or `localhost`; another `--host` is refused) and on a free
port unless `--port` names one. Every request needs the run's session: the printed link
`/auth?nonce=<n>` works **once** and sets an `HttpOnly`, `SameSite=Strict` cookie, then lands on the shell; a spent or
unknown link answers 401. A program can send `Authorization: Bearer <token>` instead. `/api/health` is open.

The token is new on each run, or comes from `BRICKSMITH_PORTAL_TOKEN` (at least 32 characters) when a parent process
needs to hold it. A caller that holds the token mints a fresh link with `POST /api/session/nonce`.

`--read-only` refuses every change through the portal; `--panel <id>` (repeatable) shows only those panels.

## The desktop handshake

A desktop app starts the portal as a child and reads **exactly one line** of its standard output:

```bash
BRICKSMITH_PORTAL_TOKEN=<token> bricksmith portal serve --project <dir> --json --port 0
```

```json
{"ok": true, "url": "http://127.0.0.1:<port>/auth?nonce=<n>", "port": <port>, "pid": <pid>}
{"ok": false, "code": "port-in-use", "message": "port 8000 on 127.0.0.1 is already in use"}
```

The socket is bound before the line is printed, so the URL already accepts connections. A failure is the second form
with a non-zero exit; its `code` is one of `port-in-use`, `missing-extra`, `config`, `usage` or `not-loopback`. The
parent opens `url` in its window, keeps the token for its own API reads and stops the child to stop the portal.

## Run it as a Databricks App

```bash
bricksmith portal serve --on-behalf-of --allow-host <app-host> \
  --role-group viewer=<group> --role-group operator=<group>
```

With `--on-behalf-of` the portal authorizes the caller the platform proxy forwards, as the
[monitoring app](monitoring-app.md) does: `--allow-host` names the Host headers it accepts (required), `--role-group`
maps workspace groups to `viewer`, `operator` and `approver`, and the port comes from `DATABRICKS_APP_PORT`. There is
no nonce link in this mode.

In this mode no panel writes to the specs. The portal does not tell the project's launcher who is calling and never
pushes the spec store, so an approval would be recorded as the app's and a restart of the app could lose it. Every
such write is refused with 403 before the launcher starts, and the screens offer none: rank, new task, note and
approve in the Tasks panel, the `fix` decision of [Genie](#triage-genie-answers), **Open review** in
[Models](#models-panel) and **Turn gap into spec** in [Quality](#quality-panel). The Genie `backlog` and `discard`
decisions write only the triage log and stay. Write from a portal on your own machine or with `cq specs`.

## Steer the specs from the Tasks panel

The built-in **Tasks** panel (section Tasks) reads the project's quenching spec store. It goes through the project's own
launcher (`.agents/quenching/bin/cq`, or `QUENCHING_CQ`) when one exists. Otherwise it reads the `quenching` store
branch, and then it cannot write. With neither, the panel is `unknown` and says why. Its summary counts the specs
waiting for a person, and its inbox lists them.

| View | Route | What it shows |
| --- | --- | --- |
| New task | `#/tasks/new` | the board with the capture dialog open; the navigation's **New task** button opens it |
| Board | `#/tasks` | open specs in columns by derived stage, in rank order. A card carries id, title, epic, tags, assignee, complexity and age in days, and, for a spec in execution, its tasks done of the total; one that waits for a person is outlined and says **Decide**, and the blocked and agent markers are words too |
| Spec | `#/tasks/spec:<id>` | a header with the facts and the stage track, then what waits for a decision, then four tabs: Overview (the written sections, the next tasks and what is still to write), Tasks (each with the short sha of its commit, linked when `origin` is on GitHub, GitLab or Bitbucket), Decisions (with the discoveries) and Records |
| Epics, Epic | `#/tasks/epics`, `#/tasks/epic:<id>` | key figures, the goal in the words of the epic's own spec, one table grouped by wave (with each member's tasks done and, while it is open, its age), the spec in focus at the side (what it depends on and what it unblocks) and the `after` edges drawn |
| Decision queue | `#/tasks/decide` | everything waiting on a person: approvals and decisions, of specs that are not epics (the board and the panel's summary and inbox leave epics out too) |

A spec with a blocked task (`- [!]`) shows as **Blocked** and waits in the decision queue, whatever its stage. The age is
counted from the spec's `date` in the full listing (`cq specs list --full`), and the task counts come from one
`cq specs status --specs` call for every 20 open specs. When the counts are not read (a launcher without that call, a
timeout), the screens say so: a count is then a floor or *not known*, the queue never says that nothing waits, and an
epic with no bad state read is **Not known**.

The dates of a spec carry no time zone: the launcher writes them in the local day of the machine. So the portal counts
an age, tells whether a target has passed and dates an approval in the local day of the machine it runs on. The days of
the deliveries in the Portfolio are local too. `cq specs rank` counts its own `ageDays` in UTC: near midnight it can differ
by a day. The times of runs and events stay in UTC.

The board groups the same cards by stage, complexity, epic or person, and filters by epic, tag, person and text. The bar
at its foot counts what waits, the active agents, the blocked and the executing specs; press a count to see only those.
Its links open the epics and the decision queue. Every view shows the `cq specs …` command that answers the same question.

An epic carries the same word and reason as its Portfolio row. When the schedule cannot be read, that word is **Not
known** and the members stay. A section that could not be read says so in its own place, with **Read again**; it is never
listed as still to write, and the portal does not cache that answer.

Writes go through the store's own CLI verbs, and the store accepts or refuses them:

- **Rank**: drag a card within its column, or use its ↑ and ↓ buttons, then confirm. This changes rank only, never
  the stage. If the board changed since you loaded it, the move is refused (409), the conflict is shown and the board
  reloads. The ranking goes by class of service, due date, milestone and cost of delay before the rank, so a move past a
  spec that one of these places is refused with the reason, and nothing is written. A move writes the fewest levels that
  give the order. A launcher that does not send the `group` of each spec in `cq specs rank` gets no move, and the board
  says why.
- **New task**: the capture dialog creates a spec that holds its title and problem, in one write. A refused one leaves
  nothing in the store and says which field to correct, without repeating what you typed. The problem needs text, and
  a line of it may not start with `## `, which would open another section.
- **Note**: adds a discovery line to a spec.
- **Approve**: available on the page of a ready spec, and needs the `approver` role. It covers the text you read: when the
  title or a section changed after the page was read, the approval is refused with what changed and the page shows the
  text as it is now. Notes added to Discoveries do not count as a change. The decision queue and Home show no text, so
  they open the spec. In a portal that an agent started, the page shows the command to run in a terminal of your own in
  place of the button.

A form sent twice, by a second click or after an answer that got lost, writes once and gets the first answer again, on
these forms and on the [Genie triage](#triage-genie-answers), the [Models](#models-panel) review and a
[Quality](#quality-panel) gap. On those three, a form changed after it was sent is a new one, and so is a form
opened again. Each panel remembers its last 500 forms that wrote, until the portal stops. When the launcher is cut off
during a write, the notice says that it is *not known* whether it was written: look at the board before you try again.

Rank, new task and note need `operator`. Under `--read-only`, for a viewer, over the store branch or
[as a Databricks App](#run-it-as-a-databricks-app), the write controls are hidden and the server refuses the writes.
Writes stay pending in the store exactly as the CLI leaves them; the portal never pushes them.

## See the portfolio and the Gantt

The `portfolio` panel (section Tasks) reads the same work source as Tasks, and only reads: it has no write. Its two
views share one rule, **dates are read, never invented**. A date is the schedule's own `start`, `target` or `end`
(`cq specs schedule --all --json`); a spec with none of them is listed apart, never placed on the calendar.

| View | Route | What it shows |
| --- | --- | --- |
| Portfolio | `#/portfolio` | key figures (deliveries, median lead time, open epics, specs done, specs at risk) and one table of the open epics: rank, title and counts, team, owner, one bar of the specs done, in progress, not started and blocked, the first and last date and the epic's own target, its target quarter, its health with the reason (see below) and its next step. A row opens its waves, the stages of its specs and those at risk. Filters: name, health, team, owner and tag |
| Gantt | `#/portfolio/gantt` | dated specs on a calendar beside a column of names, grouped by epic and collapsible; each bar has the colour and the word of its state, and the epic bar says the share of its specs that are done. Dependency arrows, the critical path (outlined and marked "◆ critical"), the today line, a week or month zoom, an epic filter, key figures, the same bars as a table and the specs without dates |

**Deliveries, last 30 days** counts the specs closed as done in the 30 days that end today. An abandoned or restored
spec is not one. **Median lead time** is the median of the whole days from a spec's creation to its delivery, over the
deliveries that carry a creation day; below 5 of them there is no median. The two come from their own read
(`cq specs activity --since <instant> --kind archive` and `cq specs list --phase all --full`). A cut activity read, or an
archived spec whose outcome cannot be read, makes the count a floor (*at least*).

A count of specs (done, blocked, slipping, in progress, not started or ready to start) is written *at least* while a
spec that could change it was not read (its state, its tasks where they could move it, or the epic itself); where none
was found among those read, a dash or *not known* takes its place. This holds on Portfolio, the Gantt and the epic page,
and in the label a screen reader reads on each bar. The share of done specs on the Gantt is then rounded down. *Ready to
start* is the work source's figure; where it counts more specs than the page can tell are ready, the page counts the
specs itself, *at least*. On the Gantt, the bar of a spec that an epic lists takes that epic's verdict: an archived spec
whose pull request is not merged reads **Not merged**, on its bar and in the counts, and is neither done nor blocked.
A spec that no epic lists is *Done* once archived. A wave with no specs reads *no specs*.

A row shows the team, owner and target quarter that the epic has, and nothing where it has none. Its next step is the
first open spec of the epic that waits for nothing. The team and owner filters appear when at least two values exist,
and grouping by quarter when an epic has a target date. In a narrow window these fold into the other cells.

A member archived without delivery, such as an abandoned one, is **dropped**: it is no next step and no open spec, it
is counted apart from the epic's total, and its dates do not judge the epic. A member whose state is not known (its pull
request could not be looked up, its store could not be read or it does not exist) is **not read**: it is never offered as
a next step, the figures over it are floors and, with nothing bad read, the epic is **Not known**.

Without the launcher the store branch gives no deliveries and no lead time, and only the team, owner and target date
written on each epic.

A spec with only a target date is drawn as a diamond. A spec is at risk when it is blocked or waits on another, or when the schedule
reports it slipping. Filtering by area is not offered: the work source does not expose one.

The health of an epic is judged against today, and the reason also names a target that has passed or will be missed:

| Word | When |
| --- | --- |
| Blocked, Slipping | a spec is blocked or waits on another, or the schedule reports it slipping |
| Past target | the epic is open and its target has passed, or its dates end after the target |
| Late | the epic is open and its own end, or the last date of its specs, has passed |
| On track | nothing above; the reason counts the specs that have no date |
| Not known | the dates could not be read |
| Done, No dates, No specs, Unreadable | every spec is done; nothing has a date; the epic lists no spec; the epic could not be read |

A late epic makes the panel `attention`. With nothing bad in what was read, an epic or the dates that could not be read
make it `unknown`, and a count over the rest is written as *at least*. Without the launcher the portal reads the store
branch: blocked tasks and decisions show, and both views say that dates are not read. When a refresh fails, the older
figures stay under a line that says so.

## Start from Home

Home is the portal's first screen. It opens with a greeting, the date and how many items wait. The greeting has your
display name when the identity gives one: the full name of your user in the operating system, or in a Databricks App with
role groups the name that comes with your groups. An e-mail or a login is never used as a name. Then come up to five key
figures: the panels with something to say first (heaviest state, then most items waiting), each with its state word, one
line of text and the source. A panel that is `unknown` comes before every `ok` one. The panels beyond the five are counted
by state in one line below, each a link to its screen.

Below them, **My queue** is the merge of every panel's inbox, heaviest state first and then oldest first. A row shows the
kind of item, its title, the panel and state, its age and one button. Filter by role (`viewer`, `operator`, `approver`,
the least role able to act) with the switch beside the greeting, and by panel in the queue's head. **Today** and
**Latest failures** (failed and stuck runs, newest first) sit beside the queue, or below it on a narrow window.

Three cards show what the Jobs, Runs and Stability panels answered last:

| Card | What it shows |
| --- | --- |
| Today | The latest eight starts and ends of today's runs, from the jobs and the local run log, each a link. Today is the day of your browser's time zone. |
| Health by domain | The monitored datasets by the `domain` they declare: the worst state, how many are critical, attention and unknown, and the open alerts. A critical alert that is open makes its dataset critical whatever its light says. A domain opens Stability with its datasets only (`#/stability/~domain:<domain>`). With no declared domain there is no card. |
| Next runs | The next five runs of the jobs with a cron schedule that is on, in your time zone, with the time in the job's own zone when it differs. A job that starts by a trigger has no cron schedule, so it is not listed. |

These cards start no read of the workspace. Each uses the answer its panel gave you last, which the figures and the queue
renew, so right after a start a card may say that a panel *has not been read yet*. When a later read failed, the card keeps
the older answer and says from when it is. When a read did not cover the whole day, Today says from what time it does: the
Jobs panel reads up to 100 runs of each job. `GET /api/panels/home/now` gives the same as JSON, with the times in UTC.

An item may carry a primary action. Today the Jobs panel offers **Repair** on a failed run (role operator); a spec that
waits for approval opens its page, where the text is. The button runs the panel's own write, so its role check, audit
and `--read-only` refusal still apply, and a read-only portal shows the button disabled. A panel declares it on its
inbox item: `InboxItem(..., role="operator", action={"label": "Repair", "write": "repair", "body": {...}})`.
The same aggregate feeds `/api/summary` for the tray. A panel that is not set up in this project (`"unset": true`) does
not change its state, and `set_up` counts the panels that are; Home, About, Help, Settings and States belong to the portal
and do not count. Runs and Agent sessions need no configuration: they count from the first run or session of this project,
and until then say *no run yet* and *no session yet*, also with `"unset": true`. A panel whose table in `bricksmith.toml` is wrong was set up, so it is named as one that could not be read.

`waiting` counts what a person can act on. An inbox item that says something was not read (`kind` `unread`) is listed,
marked *not read*, and counted nowhere: with only such notices the bell and the badge show `?`. The footer of Home shows
the heaviest state among the panels, in the order `ok`, `unknown`, `running`, `attention`, `critical`, leaving out those
that are not set up. It is `unknown` while a panel has not answered, when no panel of the project is set up, and instead
of `ok` while something was not wholly read.

When a panel's inbox cannot be read, Home and the bell name the panel and the reason, keep the items of the others and
write the count as *at least*. A panel that read only a part (`"partial": true` in its summary) is named too, and its
count is a floor. They say *nothing waits* only when every panel answered in full. Only Home and the open notices read the
inbox; on another screen the bell counts the panels' summaries and says so, and it keeps naming a panel whose inbox failed
until that inbox answers. `GET /api/inbox` lists those
panels in `unread` (`panel`, `title`, `reason`) beside `items`. A panel that is not set up has no inbox to read, so it is
not listed there ([Read outcomes](../standards/design/read-outcomes.md)).

Summaries are computed concurrently and cached per user, so one slow panel (a data panel waking a warehouse) never
holds the others back. `/api/panels` waits a quarter of a second for summaries it does not hold yet and `/api/summary`
a second and a half; a panel still computing is shown `unknown` with *the summary is still loading* (and
`"pending": true` in the JSON), and the shell re-reads the list every two seconds until it lands. A summary is fresh
for 30 seconds; after that the last one is served while a new one is computed in the background, and a write to a
panel drops its summary. `bricksmith portal serve` starts computing every summary right after it starts, so the first
page and the first tray poll usually find them ready.

**Read again**, at the foot of the navigation or in a notice, reads the sources past the portal's cache and past what a
panel keeps itself (the answers of the spec launcher, your own reads of the monitoring screens, whichever screen you
press it on), once per press. The billing
figures are the one exception: billing statements start only from Costs, which keeps an answer for five minutes, and a
press on any other screen does not renew it. Press **Read again** on the Costs screen for new figures.
The periodic refresh uses the cache. A program asks for the same with the header `x-read-again: <any new id>` on
`/api/panels`, on `/api/inbox` or on a panel's read; requests that carry the same id share one bypass per panel.

A panel whose summary fails is `unknown` with one short line, never the raw statement error: a missing table reads
*table or view not found* (the Stability panel adds `run bricksmith monitor stability check`), and a denied
grant, a stopped SQL warehouse and a timeout each have their own reason. Any other failure shows its type alone, such as
*the summary failed: RuntimeError*. No screen, answer or log line repeats the text of the error, because it can hold a
password, a token or a statement. To find the cause:

- **The portal's log** names each error of the chain with the file, the line and the function that raised it.
- **A command** that reads the same source prints the text to you: `bricksmith stability status` for the monitoring
  tables, `bricksmith ops diagnose --run-id <id>` for a job run, `bricksmith ai check` for an AI provider and
  `cq specs list` for the specs.

A read of the specs that fails says the code of the refusal: *the specs could not be read (sp-git-fetch)*. A write that is
refused also says the launcher's message, with secrets masked, because it tells you what to change.

## Triage Genie answers

The **Genie** panel (AI section) reads the workspace's Genie spaces through the Databricks SDK with the explicit
`[portal] profile` (or, as a Databricks App, the caller's own token). *Genie spaces* is one table of the spaces with a
side detail (description, sources and triage counts). *Conversations* lists the messages of the recent conversations of
one chosen space, filtered by what waits for triage, with the question, the answer, the SQL, any failure, the user's
feedback and the triage form in the side detail. It reads the space's conversations and then each one's messages. One
page of each Genie listing is read: where there are more, a conversation cannot be read or a space lists no source, the figures say
*at least* or are left out.
A space that lists no source shows a dash, because a detail that could not be read looks the same.

A message that failed or got negative feedback waits for a **triage**: pick one class (source-field, grain-measure,
filter-value, join, business-logic, ground-truth, conflicting-instructions, missing-data or out-of-scope) and a decision.
`fix` captures a spec through the work source (the Tasks panel's launcher) and keeps its id in the row; `backlog` keeps
the message in the Genie inbox; `discard` closes it. **Suggest class** asks a `bricksmith.ai` provider for a proposal
only when you click it, and you still confirm before saving.

Every triage is appended as one line of JSON to `genie-triage.jsonl` in the user's state directory, never in the
repository and never rewritten; the latest row of a message is its current triage and earlier rows stay as history. A
`fix` refused by the work source (a read-only store, a viewer role) appends nothing. When a `fix` captured its spec and
the log could not be written, the screen says the spec number; the same form sent again captures nothing more.
[As a Databricks App](#run-it-as-a-databricks-app), `fix` is not offered and the server refuses it.

A line of the log that cannot be read (cut, not UTF-8, not an object, or an object without a space, a message, a class
and a decision that this version knows) is counted, and reading never changes the file. The panel is then never `ok`: it
is `attention` while the latest readable triage of some message is `backlog`, else `unknown`. A count of triages says
*at least*, and where that would be zero it is a dash or is left out. In *Conversations*, **To triage**, **Failed** and
**Negative feedback** stay exact numbers and can be too high, because a triage on an unread line is not seen; the
screen's notice says that a message may have one. That notice and the panel's summary say how many lines and which
file; the bell and the inbox say only how many.

As a Databricks App, each person reads Genie with their own token, also when a `profile` is set, and the portal keeps no
client of theirs after the request. All of them write to one triage log, and a text in it can quote a space that another
person cannot open. So the question, the SQL, the instruction and the note of a row show only to the person who recorded
it, by the e-mail the platform forwards. Others see the ids, the class, the decision, the author and the time, with words
that say why the text is hidden, on the screen, in the inbox and in what the assistant reads. A row with no author shows
its text to nobody there. When you triage a message that another person triaged, the form starts with no text and your
triage becomes the current one. The log file keeps every text: a portal on your own machine shows them all, and so do the
commands that read the file.

`[portal.genie]` accepts `triage_path` (another file), `provider` (an `[ai]` provider name) and `limit` (conversations
listed per space). A wrong value there makes the panel *not known* with the reason; an empty string is a wrong value, so leave the key out to keep
its default. The same holds for `claude_home`, `opencode_db` and `opencode_url` in `[portal.sessions]`. The link to a
session keeps the scheme, host, port and path of `opencode_url`; a user, a password or a query in it is left out, and the
browser asks for the login.

The reason of a wrong value names the key and the form it expects, and never repeats the value: open `bricksmith.toml` to
see it.

## Configure it in `bricksmith.toml`

```toml
[portal]
profile = "my-dev-profile"   # explicit; DEFAULT is refused
warehouse = "<warehouse-id>" # what the data panels read
panels = ["about"]            # omit to show every registered panel
refresh_seconds = 60          # at least 5
notifications = true          # desktop tray alerts; the tray reads it, the portal stores and validates it
```

A `profile` this machine does not have makes Jobs, Costs and Genie *not known*, and also each panel whose own setting is
there and needs the profile: Stability and Model monitoring with a `scope`, Models with `scopes`, BI with `dashboards`.
Without that setting (no `scope`, no `scopes`, nothing declared for BI) those panels are still *not set up*.

A missing file or table gives the defaults; an unknown key is refused. The flags `--profile`, `--warehouse`, `--panel`
and `--refresh-seconds` override the table.

### The project's brand

The package carries no logo: a project keeps its own in its repository and declares it.

```toml
[portal.brand]
logo = "assets/logo.svg"   # SVG or PNG inside the project, up to 256 KB, drawn for a dark background
name = "Data platform"     # the name beside the logo; the default is the project directory's name
accent = "#0f7b6c"         # the colour of the main action and of what waits for a person
```

Each key is optional. The logo is shown 17 px high (at most 140 px wide) in the top bar, which is graphite in both
themes. The portal reads the file once, when it starts, and serves those bytes at `/brand/logo`; no request names a
path. A path that is absolute or leaves the project (a symlink included), another file type, content that does not match
the extension, a file over 256 KB or a null character stops the start with a configuration error. The logo is drawn as
an image and served with `nosniff` and a policy that runs nothing, so a script inside an SVG does not run.

The accent reaches the page as the generated stylesheet `/brand.css`, because the content security policy allows no
inline style. The soft, text and on-graphite variants are derived from it, each moved toward black or white only as far
as it needs to keep its text at 4.5:1 in both themes, so a very light or very dark colour shows as a darker or lighter
shade where it is text. **Settings** shows the brand in effect.

## Help, Settings and States

The **Support** section holds these screens, which need no workspace, and **About**.

- **Help** opens with a search band, then one card per navigation section, the keyboard shortcuts and a table of every
  registered panel (project panels from the entry point group included) with its data source and the equivalent CLI
  command. The search box filters that table by any of those words; a section card narrows it to the section.
  A **Glossary** card shows the terms of the project's `docs/glossary.md`, which the same search box filters. A term is
  a list item with the term in bold or as a link, then a dash or a colon and its definition
  (`* **Spine** — the population of keys.`); under a `Terms` heading, only that section is read, and a list entry or a
  table row of another shape there is counted as left out (a plain paragraph is not). The text is shown as text, and of its links only web addresses stay links. The
  file is read only when it is a file inside the project of at most 256 KB; otherwise the card says why.
- **Settings** shows one group at a time, picked from a side list. It reads `bricksmith.toml` and edits the profile name, warehouse id, enabled panels, refresh interval,
  desktop notifications, the default AI provider and the default provider's model. **Preview change** shows the edit as
  a diff and writes nothing; **Save** (role approver, refused when the portal is read-only) validates the whole file the
  way the portal and `bricksmith ai` will load it and writes it atomically. Only the keys you changed are touched:
  comments, other tables and key order stay yours, and a value that would not load (the `DEFAULT` profile, a refresh
  below 5, an unknown panel or provider) is refused with the reason and nothing is written. Only names are stored, never
  a credential, and provider definitions stay in the file. Saved settings apply the next time the portal starts; the
  screen says so while they differ from the running ones. The file as it is, and the diff, show only to a person who can
  save: an approver, or everybody when roles are off. Others see it with what looks like a secret hidden, and the screen
  says so.
- **States** is a gallery of the shared states (the five state words, loading, empty, error, offline, refused and
  unavailable), each naming the problem and the remedy, rendered by the same components every screen uses; the browser
  tests pin it.
- **About** lists the project the portal serves and the bricksmith and Python that run it.

**Agent sessions** (section Development) shows the figures of the listed sessions, one tile per worktree with its latest
session, a table filtered by state and harness, and the chosen session with its resume command. It only reads. A session
started in a subfolder of the project or of one of its worktrees is listed too. A Claude Code transcript that may be of
such a subfolder and names no working folder is left out and counted, so the counts read *at least*. A source
that cannot be read (Claude Code, OpenCode or the list of git worktrees) is named with the reason, the counts of the other become *at least*, and the
panel is `unknown` unless a session is active; *No agent sessions found* means that every source answered.
With no session of this project the panel does not count in the state of the tray, the bell or Home.
A Claude Code session belongs here by the folder its transcript names, so sessions from before the project was moved are
not listed, even when their transcripts came along: nothing says that another folder is the same project. A transcript
left out this way is counted, as *N transcripts of another folder left out*; so is one that starts in a folder of the
project and ends outside it, or the reverse from a folder whose transcripts look the same. It was read, so no count reads
*at least* for it. That is said only when it is proved: when a line that cannot be read, after the last folder named (or
before the first one, for a transcript filed below a folder of the project), may be what puts the session in the
project, it counts as unreadable instead, and the counts read *at least*.
While it runs, the portal keeps what it found in up to 10,000 transcripts: a kept transcript that has not changed is not
read again, and one that grew is read from where it stopped; past that number, the others are read again at each reading.
Nothing of it is written to disk. The first reading after the portal starts reads every transcript of the project's
sessions.
The detail of a Claude Code session gives the tokens in its context at the last reply (request and answer), or why they
are not known: no reply yet, a compaction since, or a later line that could not be read. OpenCode keeps totals only, so
nothing about context shows for its sessions.

### Search and account

The **Ctrl+K** palette lists the screens. What you type also finds, under a heading each, the open specs (by title or
number), the jobs and the monitored datasets, at most eight of each with a count of the rest. It searches what the
portal already holds for you: the last answers of Tasks, Jobs and Stability, asked from `GET /api/find` when the
palette opens and filtered in the page, so typing reads nothing. A kind that was not read, could not be read, is not set
up, has a wrong setting, is cut (only the first jobs) or is older than a failed read says so under the list, with a link
to its screen; *Nothing matches* stands alone only when every kind was read whole. A job result opens that job on the Jobs screen.

The **account button** shows your initials and, when opened, your name (or your login, when the portal knows no name),
the CLI profile and how the portal reads, from `GET /api/account`, which answers about the caller only. Under a
Databricks App some screens read on your behalf and others with the portal's own identity. There is no sign-out.

### Keyboard shortcuts

| Keys | Action |
| --- | --- |
| `Ctrl K` or `Cmd K` | Open the search palette (again to close) |
| `/` | Open the search palette |
| `?` | Open Help |
| `Esc` | Close the palette, the assistant or a dialog; focus returns to where it was |
| `Arrow Up`, `Arrow Down`, `Enter` | Move through and open a palette result |
| `Tab` | First stop is **Skip to content**, which focuses the screen; the palette keeps focus inside it and reaches the links under its list |

Shortcuts other than `Ctrl K` are ignored while you type in a field. Opening a screen moves focus to the content and
announces it to screen readers. Every state carries its word and symbol, never colour alone. The browser suite runs an
accessibility check (names, labels, landmarks, headings, duplicate ids and a contrast of 4.5:1 for text of any size) over every built-in screen
in both themes. **Skip to content** is measured while it has the focus. Disabled controls and text only a screen reader
gets are left out; `tests/unit/portal/browser/a11y.py` lists every exception with its reason.

### What every screen keeps

`tests/unit/portal/browser/test_fidelity.py` opens every route of every built-in panel, filled with invented data under
120-character names and a 30-character project name, in both themes at 980 px and 1440 px. On each one:

- the page never grows wider than the window, the top bar stays 48 px high and a new screen opens at its top;
- every text reads at 4.5:1 or better, the labels of a drawing and the placeholder of a field included;
- the blocks use the whole width, neighbouring buttons keep 8 px, and the assistant button covers no control at the end
  of the page;
- a long name leaves the columns beside it in view;
- the text a chart draws reads at 4.5:1 too, measured from the colours given to the chart, and so does every group of
  Settings.

`test_fidelity_details.py`, beside it, holds what happens while you work: data that arrives and a refresh that ends take
no control away and never move the focus, and every bar, segment and dot has the colour of its legend. It also opens
states no route does (the palette, dialogs, the assistant, the other views of a chart) and measures their text.

A new built-in panel fails the suite until `fidelity.py` gives it data and lists its routes. The rules behind these
checks are in the [brand standard](../standards/design/brand.md).

## Jobs and Runs

**Jobs** and **Runs** (section Engineering) are each a table beside the detail of the chosen row, described in
[Jobs and runs](jobs-and-runs.md).

## Stability and model monitoring panels

Two built-in panels bring the [monitoring app](monitoring-app.md) into the portal without forking it: **Stability**
(section Engineering, from the catalog to the column) and **Model monitoring** (section MLOps, by model version). Each
opens the app's own pages: the overview, then a detail with the Series, Alerts, Runs, Marks (stability), Parameters and
Replay (model) tabs, at `#/stability/<name>~<tab>` and `#/model-monitoring/<name>~<tab>`. The overview's own Alerts tab, the
queue of every dataset or model, is at `#/stability/~alerts` and `#/model-monitoring/~alerts`. The portal mounts the same
routes the app serves, at `/api/monitoring`, so every behavior of the app (the acceptance window, bulk decisions, the
conflict on a stale write, the roles of viewer, operator and approver) is the same here; a decision, a mark or a
parameter proposal is the same append-only row, signed by the portal user, never by a field of the request.
`--read-only` refuses every one of them.

Both panels are `unknown` with the reason until the project says where its monitoring tables are. Without a `scope` or a
warehouse they are not set up; a wrong value in the table is *not known*, whatever else is missing:

```toml
[portal]
profile = "my-dev-profile"        # locally an explicit profile; on behalf of the user the caller's token is used
warehouse = "<warehouse-id>"

[portal.monitoring]
scope = "<catalog>.<schema>"      # required: where the monitoring tables live
stability_prefix = "stability_"   # defaults shown
model_prefix = "model_monitoring_"
serving = false                   # true: read the serving tables the runs write
settings_table = "<catalog>.<schema>.monitoring_settings"  # turns on the parameters tab
job = "<job-id>"                  # the job the reprocess and rerun actions start
```

Each panel's summary is `critical` when a dataset or model is red or a critical alert is open, `attention` when one is
yellow (or a model reports errors) or a limit proposal waits for an approver, `ok` when at least one is green, and
`unknown` when none was judged. Only a green light reads `ok`: a dataset or model version with no rule, no light or a
word the portal does not know is `unknown`, and the text counts those beside the red and yellow ones. A model whose errors count is no number is `unknown` too. The
inbox lists the critical open alerts and the limit proposals awaiting approval, each linking to the tab that settles it.
When the alerts or the proposals cannot be read, the other one stays, one `unknown` item gives the reason, and a panel with
nothing worse is `unknown`. The length of the settings table does not matter: the panels ask only for the proposals that
wait. When more of them wait than
[one read takes](monitoring-app.md#changing-parameters-from-the-app), only the newest are read: the panel adds one
`unknown` item saying from which date they were read.
Lakebase acceleration stays with `bricksmith app`.

## Models panel

The **Models** panel (section MLOps) lists the Unity Catalog registered models of the scopes you name, with each model's
aliases, version count, latest version and its model-monitoring state (a word and a glyph), with key figures and, when
monitoring is configured, a filter by state. The side detail of the chosen model shows its versions (state `active` or `retired`, aliases, run) with the newest
review events and the alias history that [`bricksmith model`](models.md) records as registry tags. The screen is
read-only over the registry: it never retrains, promotes or moves an alias. **Open review** captures a spec titled
"Review model <name>" through the project's quenching launcher, and nothing else changes.
[As a Databricks App](#run-it-as-a-databricks-app), the button is not offered and the server refuses the request.

```toml
[portal]
profile = "my-dev-profile"        # an explicit profile, never DEFAULT; the panel is unknown without it

[portal.models]
scopes = ["<catalog>.<schema>"]   # required: the registry scopes to list
```

The panel is `unknown` with the reason while `scopes` or the profile is missing. The monitoring state reads `not
configured` until `[portal.monitoring]` is set (see above) and `unknown` while a value in that table is wrong; a model
with a version no rule judged reads `unknown`, the critical, attention and OK counts then say *at least* or are left
out, and an empty one of those filters says that the unjudged models may belong there. Unity Catalog's registry search
takes no filter, so the listing is bounded (200 models) and the screen says when it was cut: narrow the scopes. The
summary is `critical` when a model's monitoring is red, `attention` when it is yellow and `unknown` when no listed model
was judged or when the listing was cut and no listed model has an alert. Its text says when the listing was cut, how
many models have no judged state and when monitoring is not configured; when monitoring could not be read, every model
reads `unknown`. Run as a Databricks App on behalf of the user, the panel needs no profile: it reads the registry with
the caller's own token through the Databricks SDK (never shared between callers).

## Quality panel

The **Quality** panel (section Engineering) shows which quality dimensions the project covers, with what evidence and
where the gaps are, for an auditor. You declare a closed list of dimensions and the evidence that serves each in
`[portal.quality]`; [`bricksmith.quality.dimensions`](quality.md) evaluates every evidence to `proven`, `failing`,
`stale` (a pass older than its `max_age_days`) or `missing`, and a dimension takes its heaviest evidence state, or
`uncovered` when nothing serves it. The screen opens with key figures (proven dimensions, dimensions with a gap and,
when their ledgers hold rows, late deliveries and revised periods), then one table of dimensions, filtered to all or to
those with a gap, beside the chosen dimension's evidence with its source and observation date. **Turn gap into spec**
captures a spec through the project's quenching launcher;
[as a Databricks App](#run-it-as-a-databricks-app), the button is not offered and the server refuses the request. The
screen never runs a check.

```toml
[portal.quality]
dimensions = ["completeness", "timeliness", "traceability"]   # the closed list
ledger = "quality/ledger.json"       # outcomes: [{"ref": "...", "status": "pass"|"fail", "at": "YYYY-MM-DD"}]

[portal.quality.deadlines]
sales = "2026-12-31"                 # an unproven evidence of this dataset is flagged overdue after this date

[[portal.quality.evidence]]
dimension = "completeness"
kind = "check"                       # check | freshness | readiness | lineage | retention | document
ref = "sales_no_nulls"               # matched to the ledger's ref; a document's ref is a file under the project
dataset = "sales"                    # optional, ties the evidence to a deadline
max_age_days = 7                     # optional, a pass older than this is stale
```

Every kind except `document` reads its outcome from the ledger by `ref`; a `document` is `proven` when the file exists.
No ledger, or no row for a `ref`, reads `missing`. The panel is `unknown` with the reason while the table is absent or
invalid (an unknown key, an undeclared dimension, a repeated id). The summary is `critical` when evidence fails and
`attention` for stale, missing, overdue or uncovered dimensions.

Below the dimensions the screen shows two [information-quality measures](quality.md#information-quality-measures), each
optional:

```toml
[portal.quality]
revisions = "quality/revisions.json"     # rows written by record_revision: table, period, value, version, at
milestones = "quality/milestones.json"   # milestone entries, or the output of `bricksmith milestone status --json`

[[portal.quality.deliveries]]
period = "2026-11"
milestone = "published"                  # the milestone that marks the delivery done
deadline = "2026-12-05"
cause = "upstream file arrived late"     # optional; a late or overdue delivery without one is flagged
```

When no `milestones` file is declared, or the declared one does not exist, the screen lists the deadlines and marks each
outcome as not measured. The summary then says why, counts no delivery as late, and keeps the state the evidence gives.
**Revisions** lists, per table and period, the first-published and the revised value with their versions, the
deviation and the relative deviation. **Deliveries** lists each declared delivery as `on time`, `late`, `pending` or
`overdue`, with the declaration date and author, the delay in days and the cause. A late or overdue delivery with no
declared cause turns the summary to `attention`, and the summary counts late deliveries once any are declared. Both
files resolve under the project and never outside it; an absent `revisions` file reads as no rows. An invalid `deliveries` entry
(an unknown key, a bad date, a repeated period and milestone) makes the panel `unknown` with the reason.

## The assistant drawer

The round **Assistant** button at the bottom right opens a chat drawer on every screen. It answers questions about what the portal
shows (why a job failed, what an alert means) through the providers of the `[ai]` table, so configure at least one
first ([LLM providers](ai.md)): the Databricks AI Gateway, a Claude subscription through the local Claude Code CLI, or an
OpenAI-compatible endpoint. Without a provider the drawer says how to add one.

- **Nothing is sent until you press Send.** Opening the drawer only lists the configured providers. The provider and
  model in use are always shown in its header; choose them under *Settings* (kept in your browser).
- **Context.** With *Attach this screen's context* on (the default), each message carries the panel id, the view, the
  panel's summary and the first 4000 characters of the visible text of the screen; the whole context is capped at 8000. A
  cut ends with a mark that tells the model how much is missing, and the drawer says that only part of the screen was
  sent. Switch it off to send the question alone. The text of `bricksmith.toml` and the diff of a change, on *Settings*,
  are never sent, with your role or any other.
- **Read-only tools.** The assistant may ask for the portal's own reads (the same data the screens load, for the panels
  that are available to you, with your role). It cannot change anything.
- **Usage and caps.** Each answer shows its tokens and model, and the conversation a running total. `[portal.assistant]`
  sets the caps: `max_tokens` per answer (default 1024), `budget_tokens` per conversation (60000) and `timeout_seconds`
  per answer (120).
- **Local history.** Conversations are JSON files in your state directory (`$BRICKSMITH_STATE_DIR`, else
  `$XDG_STATE_HOME`, else `~/.local/state`) under `bricksmith/portal/`, never in the repository; *Clear this* and
  *Clear all* delete them.

```toml
[portal.assistant]
budget_tokens = 30000
timeout_seconds = 60
```

The routes are `GET /api/assistant`, `POST /api/assistant/chat` (Server-Sent Events: `start`, `delta`, `tool`, `usage`,
`error`, `done`), `GET /api/assistant/conversations[/<id>]` and `POST /api/assistant/clear`.

## Add a panel

Subclass `bricksmith.portal.panel.Panel`, set its attributes and override what it answers:

```python
from pathlib import Path

from bricksmith.portal.panel import InboxItem, Panel, PortalContext, Summary


class Reviews(Panel):
    id, title, section, order = "reviews", "Reviews", "work", 10
    screen = Path(__file__).with_name("reviews.js")
    source = "the review store"
    cli = "my-tool reviews list --project {project}"

    def available(self, ctx: PortalContext) -> str | None:
        return None if ctx.config.warehouse else "no warehouse configured ([portal] warehouse)"

    def summary(self, ctx: PortalContext) -> Summary:
        return Summary("attention", waiting=2, text="two reviews wait", source=self.source)

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        return [InboxItem("reviews", "r-1", "Review the first change")]

    def reads(self):
        return {"rows": lambda ctx, query: {"rows": ["first", "second"]}}
```

Register it in your package's metadata under the entry point group `bricksmith.portal.panels` (a `Panel` instance, a
subclass or a module exposing `PANEL`):

```toml
[project.entry-points."bricksmith.portal.panels"]
reviews = "my_package.portal:Reviews"
```

The states are `ok`, `unknown`, `running`, `attention` and `critical`; the overview shows the heaviest. The sections
are `overview`, `work`, `development`, `engineering`, `data`, `bi`, `ai`, `mlops` and `support`; `icon` and `links` set
how the panel appears in the navigation ([Portal screens](portal-screens.md)). A read is served at
`GET /api/panels/<id>/<name>` with the query string as its second argument. A panel may also declare writes:
`writes()` returns `{name: Action(run, role="operator")}` (or `role="approver"`), served at
`POST /api/panels/<id>/<name>` with the JSON object body as `run`'s second argument. A write refuses by raising
`bricksmith.app.guards.Refused(status, message)`. The server refuses every write under `--read-only` and drops the
panel's cached reads after a write succeeds. A panel with a cache of its own reads past it when `ctx.extras.get("fresh")`
is true: a person asked to read again. One that keeps answers for more than one read, such as those of a command it runs,
drops them in `renew(ctx)`, which the portal calls once per press, whatever the press reads; it must be quick and read
nothing. A panel that mounts an application of its own passes the header on to it. When `available(ctx)` refuses because a
declared value is wrong, return the reason as a `bricksmith.portal.panel.WrongSetting`, before any reason that something
is missing. Set
`Summary(partial=True)` when something that may hold more items was not read, so the count shows as *at least*. `waiting`
counts only what a person can act on: list what was not read as an `InboxItem` of kind `bricksmith.portal.panel.NOT_READ`
and leave it out of the count. Raise when a read or an inbox cannot answer, never return an empty list: the
portal turns the exception into the reason. A panel that fails to load, breaks the
contract, repeats an id, is not available or raises becomes `unknown` with the reason; it never breaks the portal.

The screen module is served at `/screens/<id>.js`. Its default export is a component that receives `panel`, `view` and
`tick` and imports the shared kit from `/static/js/kit.js` (`html`, the hooks, `useResource`, `ResourceView`,
`StateBadge`, and the `Loading`, `Empty`, `ErrorState` and `Offline` states):

```js
import { html, useResource, ResourceView } from "/static/js/kit.js";

export default function Reviews({ panel, view, tick }) {
  const rows = useResource(`/api/panels/${panel.id}/rows`, tick);
  return html`<${ResourceView} resource=${rows} isEmpty=${(d) => !d.rows.length} empty="No reviews.">
    ${(d) => html`<ul>${d.rows.map((r) => html`<li>${r}</li>`)}</ul>`}<//>`;
}
```

A panel whose API is an existing ASGI application overrides `mount(portal)` and returns `(path, app)`: the server
mounts it behind the same session, guards and `--read-only` refusal (once per path, so two panels may share it). The
context carries the caller's own token on behalf of the user, and a `[portal.<name>]` sub-table of `bricksmith.toml`
is kept as `ctx.config.tables["<name>"]` for the panel to validate.

A write's screen offers no button the portal would refuse: the panel declaration lists the write names under
`writes`, and `/api/panels` carries `read_only`. A write that starts work asks for confirmation first, showing the
equivalent command (the Jobs screen's Run now and Repair do).

The shell adds the panel's title, state, source and CLI command around every screen;
[Portal screens](portal-screens.md) documents the layout, every shared component and the tokens. The page follows the
[vendored, no-build rules](../decisions/0028-vendored-no-build-interface-libraries.md): no inline script or style, data
written as text. The content security policy refuses a `<style>` element, so a screen that needs its own rules ships one
`.css` file beside its module and awaits the kit's `stylesheet(href)` at its top level.
