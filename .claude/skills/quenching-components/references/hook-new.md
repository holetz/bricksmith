---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*), Bash(python3:*), Bash(py:*), Read, Grep, Glob, Write, Edit, AskUserQuestion
---

# /quenching-components hook-new — wire ONE scoped hook

**Input**: `$ARGUMENTS` (what the hook should catch — a behavior, a rule, an observed
failure).

Installs or edits **ONE hook** in the target repo: a wiring (which decides its scope) plus,
for a `command` handler, a script under `.claude/hooks/`. The scope ladder, the handler
ladder, and the policy defaults live in
[components-command-new/capabilities.md](.agents/quenching/references/components-command-new/capabilities.md)
§Hooks. The wiring mold is
`.agents/quenching/assets/templates/automation/hook.md`.

## Doctrine
- **The rule governs; the plan proposes.** In a target repo the rule is
  `/docs/standards/automation/hooks.md`; absent + OKF bundle present → the plan offers
  creating it from `automation/hooks-standard.md`, born `authority: background`. No bundle →
  write the hook only, suggest `/quenching-align knowledge` once.
Resolve `cq` per
[align/tool-resolution.md](.agents/quenching/references/align/tool-resolution.md)
§Resolving the tool; branch on the **exit code** (0 ok · 1 findings · 2 refusal), never on prose.

## Workflow

### 1. Read the rule
Read `/docs/standards/automation/hooks.md` and confirm the bundle (`/docs/index.md` carries
`okf_version`). Rule present → it governs (a repo delta there beats the plugin default).
Absent + bundle → plan its creation from the mold. No bundle → note the tail as skipped and
plan the `/quenching-align knowledge` suggestion. **Done when:** the governing rule (or its planned
creation, or the no-bundle note) is fixed.

### 2. Name what the hook catches
State the check as **event + condition + consequence**: *"on every `Write|Edit` under
`db/migrations/`, refuse a file with no rollback section"*. A hook whose condition cannot be
stated this way is not a hook yet — it is a doctrine question for the human. **Done when:**
the one-sentence check is fixed.

### 3. Choose the rung and the handler
Walk [capabilities.md](.agents/quenching/references/components-command-new/capabilities.md)
§Hooks top-down. Scope: a check tied to ONE command's workflow → its frontmatter `hooks:`; an
operation → event + `matcher` (+ `if`); a wide event → dirty-gated or `once: true`; unmatched
session-wide only with the stated reason nothing narrower suffices. Handler: `command` first
— climb to `prompt`, then `agent`, only when the rung below cannot express the check. Then
write the **cost claim**: event × how often it fires in this repo × handler cost per firing ×
fast-path cost on no-match. **Done when:** rung, matcher, handler, and the cost-claim line
are fixed.

### 4. Draft from the mold
Fill the chosen shape from `automation/hook.md`: the wiring block, and for a `command`
handler the script — fail **open** on infrastructure (a crash never blocks), fail **closed**
on scope (an unclassifiable event matches nothing), `{}` on the fast path, a `timeout` sized
to the event's frequency, `stop_hook_active` honored on `Stop`. **Done when:** the draft
matches the mold's skeleton and the chosen action.

### 5. Present ONE plan → gate on the OK
Show: the check, the rung **and why not narrower**, the handler **and why not cheaper**, the
cost claim, the action (warn / block / born-disabled) as the human's explicit choice, and
every file — the `settings.json` MERGE shown as a diff, or the frontmatter block with its
owning command, the script, the rule if planned. Wait for the single confirmation.
**Done when:** the user has answered; declined → report "nothing written" and stop.

### 6. Apply
Merge the wiring, write the script. Never overwrite `settings.json` — read it, add this
hook's block, preserve everything else including hooks the plugin does not own.
**Done when:** every planned file is applied and the diff touches only the planned block.

### 7. Verify the wiring
```bash
python3 - <<'PY'
import json, os, subprocess
wired = json.load(open(".claude/settings.json", encoding="utf-8"))["hooks"]   # the merge left valid JSON
commands = [h["command"] for groups in wired.values() for g in groups for h in g["hooks"]
            if "/<name>.py" in h.get("command", "")]
assert commands, "no wiring names <name>.py"
payloads = ['{"hook_event_name":"<other>"}', '<one matching payload>']
root = os.getcwd()
for command in commands:
    for payload in payloads:
        for cwd in (root, os.path.join(root, ".claude", "hooks")):   # the root, then a subfolder
            run = subprocess.run(command, shell=True, cwd=cwd, input=payload, text=True, capture_output=True,
                                 env={**os.environ, "CLAUDE_PROJECT_DIR": root})
            print(os.path.relpath(cwd, root), run.returncode, run.stdout.strip(), run.stderr.strip())
PY
```
It runs the **wired command**, not the script alone: the path in the wiring is what breaks outside
the root. The first payload prints `{}`, the matching one the finding with the chosen action, and
each prints the same from both directories. An empty output means the guard did not find the script:
fix the path. For a frontmatter wiring, set `commands` to a list holding its `command:` value and drop
the `wired` line, then run `components_read(verb="lint", path=<owning-command>)`.
**Done when:** from the root and from the subfolder alike, the fast path prints `{}` and the
matching payload fires, and the wiring parses.

### 8. OKF tail and report
Bundle present: write the rule if planned, per
[knowledge-add/homes.md](.agents/quenching/references/knowledge-add/homes.md). Report: the
check, the installed scope, the cost claim **as installed**, and — for a born-disabled rule —
the exact line that enables it. **Done when:** the report states the cost claim.

## Invariants

- Merge into `settings.json` and existing hooks; delete a hook only when the human states it is obsolete.
- Never default to `block` — the action is the human's explicit choice, and an intrusive
  rule ships disabled.
- Never wire a `prompt`/`agent` handler onto a tool event without its stated reason
  (`sk-hook-llm-frequent`).
- Never install an unmatched tool-event hook without its stated reason (`sk-hook-unmatched`).
