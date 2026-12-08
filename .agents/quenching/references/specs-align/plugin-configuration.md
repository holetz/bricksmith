# `.agents/quenching.json` — the envelope and recognised namespaces

The specs front's own copy of what `.agents/quenching.json` recognises, with `.agents/quenching.json`
read as legacy while it exists — the root metadata and
namespaced declarations `specs_read(verb="config")` reads, their defaults, and the refusals a malformed value
earns. Specs live on the `quenching` branch: the file selects that store and configures the tracker card
and, for deprecated tracker backends, their transport and placement, never a repository specs
tree. Other namespaces are read by their owning front.

## Contents

`components_read(verb="read", path=<this file>)` returns the heading index; `sections=[…]` addresses one.

## The envelope and recognised namespaces

<!-- rules -->

| Key | Values | Default | Read by |
| --- | --- | --- | --- |
| `backend` | `git` · `github` · `azure-boards` (the last two deprecated) | derived from the repository remote | store selection and legacy-value refusal |
| `specs.card` | `{provider: github \| azure-boards \| none, at: capture}` | `github` on a GitHub remote, else `none` | the card layer, on the branch or here |
| `shared.worktreeSetup` | a shell command, run as written | none | the isolation cut, after `git worktree add` |
| `shared.worktreeSlots` | `{min, max, waitMinutes, pollSeconds}`, positive integers, and `setupIdempotent: boolean` | `{min: 4, max: 12, waitMinutes: 30, pollSeconds: 30, setupIdempotent: false}`, key by key; `max` never below `min` | `git_write(verb="worktree_acquire")`, `slots` and `git_read(verb="stale")` (the floor); `setupIdempotent` silences `specs_read(verb="doctor")`'s `sp-config-setup-idempotence` |
| `shared.sharedPaths` | a list of repo-relative paths | none — an absent or empty list declares no shared area | `git_write(verb="worktree_link")`, from the isolation flow |
| `shared.regenerablePaths` | a list of repo-relative paths added to the built-in Python caches (`.venv`, `venv`, `__pycache__`, `*.py[cod]`, `.pytest_cache`, `.ruff_cache`, `.mypy_cache`, `.pyright`, `.tox`, `.nox`, `htmlcov`, `.coverage`, `.coverage.*`, `*.egg-info`, `.eggs`, `pip-wheel-metadata`, `.cache`, `.ipynb_checkpoints`, `.hypothesis`, `node_modules`, the root caches `.quenching/git-base-cache.json` and `.quenching/git-ci-cache.json`, the gate's own output `.quenching/gate/` and `.quenching/gate*.log`, and the per-user bootstrap `.quenching/bootstrap/`); the slashes follow `.gitignore`: an entry with no leading or inner slash matches that name at any depth and a `*` in it matches with `fnmatch`; a leading or inner slash (`/data/`, `output/data`) anchors literally at the root; a trailing slash (`.databricks/`) only restricts the match to directories, at any depth | none — the built-in list still applies, and `build/` and `dist/` stay out on purpose | `git_write(verb="worktree_retire")`, which discards matching ignored files without `--discard-ignored`; `git_read(verb="stale")`, which classifies them as `ignored.regenerable`; and `git_worktree_adopt`, which symlinks each declared directory the primary checkout holds into a linked worktree it adopts |
| `shared.hooks` | `{"<event>": [{"command": "<cmd>", ...}]}` | none — an absent key declares no events | the command that owns the event |
| `shared.profiles` | `{"installed": ["knowledge", "specs", "design", "components", "ops", "proof", "toolchain", "delivery", "opensource", "security", "git"]}` | none — an absent key leaves all eight local fronts eligible | the align conductor's conduction scope |
| `shared.gitConventions` | `{commitSubject, branchName, prTitle, prBody, mergeSubject}` — prose directives, never templates | `{}` | the whole `git` pillar, through `git_read(verb="conventions")`; see [git/conventions.md](.agents/quenching/references/git/conventions.md) §The declared-directive layer |
| `shared.guidance` | `{autopilot, improve, develop, execute, review}` — one prose directive per flow naming the project's focus and what to be careful with; never widens a grant | none — an absent key declares no guidance | `/quenching-specs autopilot` (step 1), through `config_read(verb="show", effective=true)`; the other keys are declared and validated, not yet read |
| `shared.autonomy` | `{runAloneUpTo: none \| low \| medium \| high \| xhigh, merge: policy \| never \| dependencies \| all, maxWorkers: 1-8, maxLaunches: ≥ 1, livenessMinutes: ≥ 1}` — a bad leaf falls back to its default and is named in `warnings` | `{runAloneUpTo: low, merge: policy, maxWorkers: 3, maxLaunches: 40, livenessMinutes: 20}`, leaf by leaf | `/quenching-specs orchestrate`, the `orchestrator` and `/quenching-specs autopilot`, through `config_read(verb="show", effective=true)` |
| `shared.git` | `{integrationBranch, releaseBranch}`, branch names, and `subjectPatterns`, a list of regexes — project keys | none — no `integrationBranch` is the trunk flow: base and primary are one branch, `releaseBranch` when declared, else `origin/HEAD → init.defaultBranch → main` | `git_read(verb="base")` (`flow`, `releaseBranch`) and every caller of the base chain; with `integrationBranch` every spec is cut from it and only `/quenching-git promote` reaches the primary; a primary equal to it refuses `git-flow-collision`, and one `origin` does not carry refuses `git-flow-branch-missing` (exit 2). `subjectPatterns` (default: none, nothing judged) is read by the shipped `commit-msg` githook, from the repository file only |
| `shared.ci` | `{enforce: required \| when-present \| off, integrationEnforce: the same values}` — `integrationEnforce` applies only to a PR whose base is `shared.git.integrationBranch`, inherits `enforce` when unset, and accepts an `affected` gate record; a PR into any other base follows `enforce` and a `full` record — a project key, read raw from the repository file (the user and local layers never relax it); a bad value falls back to `required` and is named in `warnings` | `{enforce: required}` | `git_external(verb="pr_merge")` (`when-present` merges a PR with no check, `off` also with checks pending; either needs the gate record `scripts/verify_repo.sh` wrote for the PR's head — `.quenching/gate/record.json`, exit 0, scope full (an `affected` or `unknown` record proves nothing), clean tree — and a declared `gate_exit` no longer counts; a red, skipped or unreadable check refuses under every value), `/release` and the autopilot and orchestrator acceptance through `config_read(verb="show", effective=true)`, and `cq security` (`ci-enforcement`) |
| `shared.workHost` | `{target, dockerContext, runner, remoteRoot, syncFlags, syncExclude, pullBack, protectedPaths, minFreeGb}` — a bad leaf falls back to its default and is named in `warnings` | disabled until `target` is set | `config_read(verb="host", plan=true)`, which prints the dispatch steps and runs nothing |
| `shared.okfValidate` | `{warnAsError: boolean, ignoreGlobs: list of strings}` | `{warnAsError: false, ignoreGlobs: []}`, key by key; wins over `.claude/hooks/hooks-config*.json` | `knowledge_read(verb="validate")` |
| `shared.contextBudgets` | `{main, worker, conductor}`, positive integers | `{main: 200000, worker: 200000, conductor: 150000}` | `components_read(verb="session_context")`: `worker` is a **size estimate**, never a stop, and `conductor` is the stop checked between waves; `worker` is also the default of `specs_read(verb="estimate", worker_budget=…)` |
| `shared.components` | `{usageWindowDays: integer ≥ 1}` | `{usageWindowDays: 60}` | `components_read(verb="status")`: a skill no session invoked in that many days and no other body cites is listed as `sk-unused` (info), a candidate to retire that a human decides; it is emitted by `status` alone, never by the doctor, because it reads the machine's transcripts |
| `shared.cache` | `{rebuildLimitUsd: number ≥ 0, warnMinutes: integer ≥ 1, ttlMinutes: auto \| 5 \| 60, costStyle: dollars \| times}` — a bad leaf falls back to its default and is named in `warnings` | `{rebuildLimitUsd: 0.5, warnMinutes: 15, ttlMinutes: auto, costStyle: dollars}`, leaf by leaf; a long chat is `shared.contextBudgets.main` | the `quenching-cache` plugin's bar above the prompt, through `config_read(verb="show", effective=true)` |
| `shared.quota` | `{warnPercent: integer 1–100, dangerPercent: integer 1–100, intervalSeconds: integer ≥ 60, showSonnet: boolean}` — a bad leaf falls back to its default in the plugin | `{warnPercent: 70, dangerPercent: 90, intervalSeconds: 300, showSonnet: true}`, leaf by leaf | the `quenching-quota` OpenCode plugin's 5-hour and weekly band, through `config_read(verb="show", effective=true)` |
| `shared.gitIdentity` | `{allowedEmails: [address or fnmatch pattern, …]}` | none — nothing is judged | the identity gate (`git_write(verb="commit")`), failing closed on a malformed value |
| `shared.workspace.vscode` | `true` · `false` | `false` — no client file is written without the key | `cq deploy` seeds `.vscode/settings.json` and `.vscode/tasks.json` (the blocks of `common/workspace.py`) and `cq doctor` reports both; read from the repository document only |
| `shared.mcp` | `{mount: "all"\|"specs", command: [strings], cliFallback: boolean}` | none — the whole MCP server (`all`, `cq mcp`) is registered with a resolved direct Python prefix, and the grants drop each `Bash(cq …)` an MCP tool replaces unless `cliFallback: true` | `cq deploy`, from the repository document only |
| `shared.dispatch` | `{timeout: integer ≥ 6, bodies: [{path, event: PreToolUse \| PostToolUse \| SessionStart \| Stop \| SubagentStop, matcher, timeout?, if?}]}` — `if`, on `PreToolUse` and `PostToolUse` only, a list of permission rules; `path` a `.py` relative to the repository root, no `..` segment, in letters, digits, `_`, `.`, `-` and `/`; anything else refuses `ct-deploy-dispatch` | none — PreToolUse waits 30 s, and the dispatcher ends itself 5 s before (`--deadline=25`), failing open | `cq deploy`, from the repository document only: each body joins the dispatcher handler of its `(event, matcher)` and `if` rule in `.claude/settings.json`, and the dispatcher runs it in the same process as quenching's bodies; a missing file only warns |
| `shared.projections` | a list of client families; `github` today | `[]` — no client projection is written | `cq deploy`, from the repository document only; `github` writes `.github/agents/` from the same agent source, `.github/instructions/` from the target's `.agents/rules/`, `.github/workflows/copilot-setup-steps.yml` from the target's Python and `shared.worktreeSetup`, and seeds `REVIEW.md` when the target carries the standards index |
| `delivery.provider` | a provider name, declared explicitly | none — absent declares no provider; it chooses no pipeline policy | the delivery front (`delivery/config.py`) |
| `specs.artifactLanguage` | a non-empty string | none | `.agents/quenching/bin/cq specs`, on the branch or here |
| `specs.cardAt` | the sibling spelling of `specs.card.at` | none | the card layer, on the branch or here |
| `specs.chat` | `{model, budgetUsd, timeoutSeconds}` | `{sonnet, 0.50, 300}` | the portal's `--chat`; `--chat-budget-usd` wins |
| `specs.estimate.writeOnly` | a list of repo-relative paths, exact or `fnmatch` globs | `[]` — nothing is discounted | `specs_read(verb="estimate")`: a matching task file is `writeOnly: "declared by repo"`, sized but not counted; an Impact standard is always counted |
| `specs.azureStates` | `{"plans": "<state>", "archive": "<state>"}` | **none, deliberately** — refuses (exit 2, `sp-az-no-states`) rather than guess | the `azure-boards` backend only |
| `specs.azurePlacement` | `{areaPath, workItemType, discoveryTag, team, iterationPath, boardColumn, defaultSubject}` — `workItemType` retired, see `workItemTypes` below | per sub-key — `areaPath` **none, deliberately**, the rest default | the `azure-boards` backend only |
| `specs.azureColumns` | `{"<board state>": "<lane>", …}` — any subset | `{}` — falls back to `azurePlacement.boardColumn` per state | the `azure-boards` backend only |
| `specs.subjects` | `{"<key>": {name, description, parent, tags, team}, …}` | `{}` | `/quenching-specs create`'s subject proposal |
| `specs.tagCatalog` | `{"<tag>": "<description>", …}` | `{}` | `/quenching-specs create`'s tag proposal |
| `specs.workItemTypes` | `{"<key>": {description, azure, github, default}, …}` | `{}` | `/quenching-specs create`'s type proposal, `specs_write(verb="create", type=…)`, and every backend's `create_spec` |
| `specs.people` | `[{id, name, handles: {github, azure}, roles: [po \| agilist \| dev \| reviewer]}, …]` — never an e-mail | `[]` | `quenching.specs.directory` (`read_directory`, `resolve_actor`), on the branch or here; the doctor flags `sp-directory-*` |
| `specs.teams` | `[{id, name, members: [person id, …], areas, scale}, …]` | `[]` | `quenching.specs.directory`, on the branch or here; the doctor flags a member who is no person |
| `specs.areas` | `[{id, name, globs: [repository-relative glob, …], team}, …]` — the owning team is `team`, else the one team whose `areas` lists it | `[]` | `quenching.specs.areas` (`read_areas`, `infer_area`, `spec_scope`), on the branch or here; the doctor flags `sp-area-*` and `sp-team-unknown-area` |
| `specs.iterations` | `[{id, name, team, start, end, handles: {azure: <iteration path>}}, …]` — `YYYY-MM-DD` days; no `team` is a shared cadence | `[]` | `quenching.specs.iterations` (`read_iterations`, `spec_plan`), on the branch or here; the doctor flags `sp-iteration-*` |
| `specs.milestones` | `[{id, name, due, team, handles: {github: <milestone number>}}, …]` — `due` a `YYYY-MM-DD` day | `[]` | `quenching.specs.iterations` (`read_milestones`, `spec_plan`), on the branch or here; the doctor flags `sp-milestone-*` |
| `specs.classesOfService` | `{expedite: {wipLimit}, fixed-date: {leadDays}, intangible: {promoteAfterDays}}` — non-negative integers; each knob absent keeps its default | `{expedite: {wipLimit: 1}, fixed-date: {leadDays: 14}, intangible: {promoteAfterDays: 90}}` | `quenching.specs.service` (`read_policy`, `spec_service`, `rank_key`), on the branch or here; the doctor flags `sp-service-malformed` |
| `specs.flow` | `{minSamples, historyDays, cycleStart, slePercentile, trials}` — positive integers (`slePercentile` 1..99, `trials` up to 100000); `cycleStart` one of `commitment`, `execute`, `captured` | `{minSamples: 10, historyDays: 90, cycleStart: commitment, slePercentile: 85, trials: 2000}` | `quenching.specs.forecast` (`read_flow`, `history`, `sle`, the Monte Carlo `specs_read(verb="forecast")` serves, with `flow` and `capacity`), on the branch or here; the doctor flags `sp-flow-malformed` |
| `specs.rolePolicy` | `{mode, agents, actions}` — `mode` one of `enforce`, `warn`, `off`; `agents` one of `allow`, `enforce`; `actions` maps `capture`, `prioritize`, `approve`, `plan`, `scope`, `assign` to lists of directory roles | `{mode: enforce, agents: allow}`, `capture` for every role, `assign` for `po`, `agilist`, `dev`, the other four for `po`, `agilist` | `quenching.specs.roles` (`read_role_policy`, the guard every guarded write passes and the `roles` read), on the branch or here; with no person in `specs.people` nothing is checked; the doctor flags `sp-role-policy-malformed` |
| `ops.opsRoot`, `ops.router` | repository-relative paths | none — `op-config-missing` when absent | `.agents/quenching/bin/cq ops` |
| `ops.registry` | a repository-relative path | `<ops.opsRoot>/README.md` | `ops_write(verb="registry")` |
| `proof.proofRoot` | a repository-relative path | `tests` | `.agents/quenching/bin/cq proof` |
| `proof.layers`, `proof.measuredRoots`, `proof.proofExclusions`, `proof.ratchetPath`, `proof.cost` | proof declarations | documented proof defaults | `.agents/quenching/bin/cq proof` |

`specs.azureStates` is the one key whose absence is a refusal rather than a
default — a guessed state mapping would not fail loudly, it would read every archived spec as
active in half the projects it ran against.

`shared.gitConventions` is read by the `git` pillar rather than by `.agents/quenching/bin/cq specs`, and it sits here
because this table is the one home for what the file recognises. `shared` is its namespace for the
same reason `worktreeSetup` and `hooks` have it: the pillar runs inside every front's build loop.
Its two malformed shapes earn their own findings — `sp-config-unknown-git-convention` for a sub-key
outside the five, `sp-config-bad-git-convention` for a recognised one whose value cannot direct
anything.

Root-level front-owned keys such as `opsRoot`, `router`, `proofRoot`, `layers`, `hooks` and
`worktreeSetup` are legacy flat declarations. A flat or mixed document is refused with
`sp-config-unscoped` and exit 2, naming each key and its destination namespace; no namespace wins
and no value is merged.

The checker's `warnAsError` and `ignoreGlobs` are `shared.okfValidate`; `.claude/hooks/hooks-config.json`
stays the layer below, and the bundle root is the fixed `/docs/` convention no configuration names.

`config_write(verb="init", write=true)` seeds the file with every default above spelled out (the
`autonomy`, `contextBudgets`, `okfValidate` and `workHost` blocks and `specs.chat`); `config_read(verb="check")`
and `cq doctor` list the seeded keys a file lacks. They only report: an existing file is never
rewritten. A leftover `shared.codex` block (the removed Codex executor) is accepted and named in
`warnings` as obsolete for one version; it is never seeded and nothing reads it.

## The local layer, the scopes and the one writer

<!-- rules -->

`.agents/quenching.local.json` is this repository on this machine: the same envelope, kept out of
git through `.git/info/exclude`. Each key carries a **scope** in the registry
(`config_read(verb="schema")` prints it), and the scope places the local value:

| Scope | The local layer | Keys |
| --- | --- | --- |
| `machine` | wins over every file | `shared.worktreeSlots` (but `setupIdempotent`), `shared.workHost`, `shared.contextBudgets`, `shared.cache.ttlMinutes`, `shared.quota.intervalSeconds` |
| `either` | fills a key the project leaves out; the project wins | `shared.autonomy`, `shared.components`, the rest of `shared.cache`, the rest of `shared.quota`, `shared.okfValidate`, `specs.chat` |
| `project` | ignored and named in `localConfig.ignored` | everything else — the team's contract |

`config_write(verb="set", key=<key>, value=<value>, layer="project|local")` and `unset <key> --layer …`
are the only writers: each validates the value against the registry, refuses a `project` key in
the local layer (`cq-config-scope-project`), keeps every other key and its order, and adds the
local file to `.git/info/exclude` on its first write. `config_read(verb="show", effective=true)`
names the layer each value came from, `local` included.

`cq doctor --setup` previews a minimal file from the detected provider and `--write` confirms it; it records the deprecated root `backend`, so prefer `config_write(verb="init")`.
