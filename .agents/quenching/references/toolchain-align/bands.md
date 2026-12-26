# Toolchain finding disposition bands

<!-- rules -->

The toolchain finding codes, their disposition bands and the manifest, lock,
runtime, shared-key and packaging closure shapes. The common axis is defined in
[`front-align/mold.md`](.agents/quenching/references/front-align/mold.md) §Disposition bands. The judgement boundary is below.

## Mechanical findings

The align may close mechanical findings in the same pass. It regenerates from the declared source,
preserves authored text outside a generated block, and re-runs the verifier.

| Code | Severity | Closure |
| --- | --- | --- |
| `tc-lock-stale` | `error` | Regenerate the lock from the declared ecosystem source and re-run the verifier. |
| `tc-config-duplicate` | `error` | Apply the declared arbiter and remove the duplicate source. |
| `tc-generated-stale` | `error` | Regenerate the tool-configuration block from its deterministic source while preserving authored text outside the generated zone. |

## Structural findings

The align may apply structural findings after the one plan authorization. It makes one bounded
shape repair per affected declaration and re-runs the verifier before reporting the result.

| Code | Severity | Closure |
| --- | --- | --- |
| `tc-runtime-drift` | `error` | Align the language declarations under the target's chosen version source, or hand the version choice to the target owner when none is declared. |
| `tc-tool-unpinned` | `error` | Add the reproducible pin in the declared toolchain home; selecting a version where none is evidenced remains a target-owner decision. |
| `tc-build-backend-missing` | `error` | Add or repair the backend only when the target's build contract identifies it; otherwise report the missing decision. |
| `tc-manifest-unreadable` | `error` | Repair the syntax or encoding of the manifest the finding names, keeping its declarations, then re-run the verifier. |
| `tc-key-unarbitered` | `error` | Apply the shared arbiter-by-key contract; report ambiguous ownership. |

## The judgement boundary

| Code | Severity | Owner action |
| --- | --- | --- |
| `tc-slots-packaged` | `warn` | Exclude `/.worktrees/` in the file the finding names; the align edits no packager unasked. |

These policy choices also stay outside the verifier until a target contract makes the decision
statically decidable:

- formatter and ruleset selection;
- upgrade cadence and dependency policy;
- adopting a lock where none is required by the target ecosystem;
- selecting a language version, tool pin or build backend where no source is declared.

The align reports evidence and an executable closing action for such a choice when it encounters
one. A future judgement code is added to the standard and to this mapping together.

## The complete mapping

The nine codes have one and only one disposition:

| Band | Codes |
| --- | --- |
| Mechanical | `tc-lock-stale`, `tc-config-duplicate`, `tc-generated-stale` |
| Structural | `tc-runtime-drift`, `tc-tool-unpinned`, `tc-build-backend-missing`, `tc-key-unarbitered`, `tc-manifest-unreadable` |
| Judgement | `tc-slots-packaged` |

A closure names a concrete regeneration, bounded repair or handoff; "fix the lock" without an available action is not a closure.

<!-- rationale -->

Deterministic lock and generated-block changes have mechanical repairs, cross-file declaration
repairs are bounded structural changes, and an absent target policy stays with the human who owns
the build risk. Severity is independent of band.
