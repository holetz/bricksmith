---
allowed-tools: Bash(cq specs handoff:*), Bash(cq git workarea:*), Bash(cq specs artifact:*), Read, Write
---

# /quenching-specs handoff — compact the conversation into a handoff

**Input**: `$ARGUMENTS` — optionally a spec id, then the focus of the next session (what it will be used for).

The handoff is a file the next session READS BEFORE IT ACTS, and it belongs to a spec whenever one
exists: `specs_write(verb="handoff_write")` stores it on the `quenching` branch under
`specs/artifacts/<id>/` (or `specs/artifacts/_handoffs/` when no spec owns the branch), sends it,
and prints the block the next session starts from. This flow spends the main model.

## Workflow

### 1. Fix the next session's focus

Use `$ARGUMENTS` when provided. When it is omitted, use the main unfinished objective in the
current conversation as the focus. **Done when:** the focus is fixed in one sentence.

### 2. Read the facts, never recall them

```text
specs_read(verb="handoff_facts")
```

It reads this session's transcript and returns the branch, the spec that owns it (`spec`, or
`null`: no spec, never an invented one), the files edited, the commits made and the user's last
real message. An id stated in the conversation or in `$ARGUMENTS` wins over `spec`. A refusal
(`sp-handoff-no-transcript`) leaves the facts to the conversation, and the report says the facts
were not read. **Done when:** the spec id or its explicit absence is decided, and the facts are in
hand or their absence is stated.

### 3. Draft it on the template

Resolve the work area's handoff folder with `git_write(verb="workarea", subject="handoffs")` and
write the draft to `<path>/<name>` with the Write tool, `<path>` the folder it returned and `<name>`
any file name: that folder is the sanctioned ephemeral location (the primary checkout's
`shared.workArea`, shared by every worktree; undeclared, the legacy `.quenching/handoff/`). Follow
`.agents/skills/quenching-specs/references/handoff/template.md` section by section, for the fixed focus:
`## Last Request` copies the facts' `lastUserMessage` verbatim, and a closing `## Facts` lists the
branch, the spec, the files and the commits exactly as step 2 returned them. Reference existing
PRDs, plans, ADRs, issues, commits, diffs, or other artifacts by path or URL instead of duplicating
their contents. **Done when:** the draft carries `## Last Request` and `## Next Actions`, enough
context to resume the work, and points to existing artifacts rather than copying them.

### 4. Store it through the door

<!-- cli: flag -->
```bash
.agents/quenching/bin/cq specs handoff write --from <path>/<name> --focus "<focus>" --push --json
```

`specs_write(verb="handoff_write")` publishes no `push`, and the push is what makes the handoff reach the next
session, so this one call stays on the CLI.

Add `--spec <id>` when step 2's id came from the conversation. The verb names the handoff
`handoff-<YYYY-MM-DD>-<focus-slug>.md`, stores it, reads it back and pushes it. Branch on the exit
code, never on prose:

- `0` → the JSON carries `locator`, `read`, `prompt`, `sent`, `local` and `block`. `local: true`
  means the write refused with `sp-artifact-unsupported` or `sp-artifact-no-store`: this
  repository has no store, and the handoff stayed in the work area's handoff folder, at the
  `locator` the JSON names (`<workArea>/handoffs/<handoff name>`, or the legacy
  `.quenching/handoff/<handoff name>`).
  `sent: false` means the push failed (offline, lease taken) and the handoff is pending.
- `sp-handoff-incomplete` → the draft lacks a required section (`missing`): add it, run again.
- any other refusal → reported as the failure it is; it never silently becomes the fallback.

**Done when:** the verb exited 0, or the failure is reported with its code.

### 5. Close with the direction block

Print the `block` the verb returned, verbatim. Its structure is literal: the locator, the command
that reads it, and the prompt that starts the next session, in that order. Its words follow the
conversation's language, which the verb reads from the root harness's `Language:` line — this
repository is `pt-BR`, so its printed form is (the verb prints the CLI read):

<!-- cli: fallback -->
```
## Handoff

quenching:specs/artifacts/2138/handoff-2026-11-01-destination.md

Cole numa sessão nova:

    Leia o handoff em quenching:specs/artifacts/2138/handoff-2026-11-01-destination.md antes de agir: `.agents/quenching/bin/cq specs artifact read --spec 2138 --name handoff-2026-11-01-destination.md`.
    Ele pertence à spec 2138; siga com `/quenching-specs execute 2138`.
```

The verb makes three substitutions, and nothing else changes:

- **No spec** → the last sentence becomes `nenhuma spec está atrelada; pergunte o que fazer`, and
  the read command loses `--spec`.
- **Not sent** → one line under the block says `não enviado — .agents/quenching/bin/cq specs push` <!-- cli: fallback -->.
- **Fallback** → the locator becomes the work area's `handoffs/<name>` (the legacy
  `.quenching/handoff/<name>` when undeclared), the prompt asks for a plain file
  read, and one line says `só local — este repositório não tem store git de specs`.

**Done when:** the block is printed as the verb returned it, every substitution it made is visible,
and a cold cache is mentioned when the bar showed one.

## Invariants

- Keep the handoff focused on the next session's work.
- Reference durable artifacts instead of duplicating their contents.
- Suggest only skills that are relevant to the recorded next actions.
- Never write the handoff into a file only this machine can see without saying so.
