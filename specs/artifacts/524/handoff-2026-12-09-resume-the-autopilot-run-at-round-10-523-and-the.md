# Handoff — autopilot run 2026-12-09, paused in round 10

## Handoff Confidence
High: every state below was read from git, gh and `cq specs` at stop time; the only unproven item is #523's full gate and its CI timings.

## Objective
Run the quenching autopilot `--until-dry`, no launch ceiling, up to 4 workers (D13 in #163), until the queue is dry, then deliver the residual decision sheet to the human. The human answered D1–D14 in #163 (all recommendations except D7, which became #519 "slim the CI as far as it goes").

## Last Request
parar os trabalhos e preparar handoff para outra sessao continuar
Status: Answered — all agents stopped, no process left running, this handoff written.

## Current Status
**Working:** main `6f29d5ff` green — local `scripts/verify_repo.sh` 10072 passed / 192 skipped in 573 s; CI run 48390434203 success. Checkout clean, no stash.
**Broken / at risk:**
- main still has the #515 under-selection hole in the worker gate only: `src/bricksmith/affected/fixtures.py` `fixture_users` adds a host's folder only under `if extra and (...)`, so an autouse override of a known fixture misses its directory. The fix is in #518's PR #430 (unmerged). CI runs the full suite, so merge evidence is unaffected.
- CI `checks` reached 891 s of its 900 s limit on PR #431 because the Playwright apt download took 571 s on a slow mirror; #523 addresses it (in progress).

## Decisions
- Round record (resumable, read first): `.quenching/autopilot/2026-12-09/rounds.md` (local, ignored).
- Human answers D1–D14: #163 `## Design`, bullet 2026-12-09 "Human answers to D1–D14".
- Round 9 policy and decisions: epic #521 `## Design`; round 10: epic #524 `## Design` (gate count rule, D10 one infra rerun per PR, #523 decision).
- Acceptance rule after #515: a verifier PASS counts only if its report ties every dated `## Design` bullet of the spec to a file:line in the diff; an unchecked bullet = FAIL. (The #515 verifier checked process only and passed a head it had failed before.)
- At most 2 full suites at once on this machine: count `pgrep -c -f '^/bin/sh scripts/verify_repo.sh'` plus any full `-m pytest` run. Performance evidence comes from CI job timings or a quiet machine.
- Transfers to the quenching repo backlog: quenching #2352–#2366 (D1/D2) and #2367 (#522).

## Completed Work
- Round 9 (epic #521): merged #515 (PR #426), #87 (PR #429, ADR 0040), #511 (PR #428), #519 (PR #431; CI test step 363 s → 249 s, xdist counts identical). Reviewer: NONE.
- Abandoned with Outcome: #86, #224, #227, #252, #253, #254, #273, #280, #338, #340, #342, #344, #345, #346, #460, #467, #496, #516, #159 (superseded by spec 331), #522.
- Created: #519, #520 (template half, deferred in #163), #523, #525, #526, epics #521, #524.
- D11: 197 merged remote `plan/*` branches deleted.

## Open Work
- **#523** (epic #524, round 10, economy mode): branch `plan/523-playwright-apt-cache`, head `f5cd257b`, pushed, worktree `../bricksmith-slot-1` (sibling of the main checkout), 1/1 tasks, no uncommitted paths, **no PR**, build claim still held. First full gate: 1 failed (`tests/unit/test_ops_surface.py::test_every_entry_point_declares_a_lifecycle_in_the_registry`), fixed in `f5cd257`; no full gate has passed since (two runs were cut at the 600 s background limit). The apt path of `scripts/ci_playwright_deps.sh` is provable only in CI (no passwordless sudo here). Baseline: install step 571 s, `checks` 891 s (run 48380469971).
- **#518**: PR #430 open, unmerged, head `c2488ac`, slot-4 held; failed its verifier twice → in #163.

## Validation Evidence
- `scripts/verify_repo.sh` on main 6f29d5ff: exit 0, 10072 passed, 192 skipped, 573 s.
- `gh run view 48390434203`: kernel, local-spark, checks all success.
- Reviewer #521 (opus) over 5e30ad69..6f29d5ff: NONE.
- Not run: full gate on #523's head f5cd257b; any CI on #523.

## Blockers
Human decisions pending in #163 (present as a sheet, option A recommended):
- **D15 — #525** examples still use the builders #87 deprecated; proof needs Databricks. ★ A: defer until a profile exists in `.env`.
- **D16 — #526** SHA-pin `ci.yml` and `copilot-setup-steps.yml` (extends D8). ★ A: authorize; may share #523's PR (both edit ci.yml).
- **D17 — #518** two verifier FAILs on the hook-scope rule. ★ A: split — merge only the carried D9 fix plus the `pytest_plugins` sole-reason fix and their tests, keep "any hook → everything"; hook scoping becomes a new spec. This closes the main hole. B: one more attempt on opus with an allow-list of hook shapes. C: defer.
Also still in #163: #208 (corporate profile), #520 (template). Out of the run: epics #6, #7, #27–#31 (D14).

## Next Actions
1. Read `.quenching/autopilot/2026-12-09/rounds.md` and epic #524 `## Design`; confirm no process runs in the slots (`pgrep -af "verify_repo|pytest"`).
2. Ask the human D15–D17 if not yet answered; record answers as dated bullets in #163 `## Design` (D16 A → add to #523's scope in #524 `## Design` before its PR).
3. Resume #523: in slot-1 run `scripts/verify_repo.sh` once in the foreground (timeout ≥ 1500 s); green → `/quenching-git pr-create 523 autonomous`; get a cold and a warm CI run and record `checks` and install-step times in #523 `## Outcome`.
4. Launch `quenching-spec-verifier` on #523 with the bullet-by-bullet rule; PASS + green CI → merge, `cq specs reconcile`, release the claim.
5. Reviewer (opus) over #524's merges, step 7 (gate on main, audit, release claims), then round 11 queue or stop dry and print the residual sheet. Resume command: `/quenching-specs autopilot --until-dry` (4 workers, no ceiling).
