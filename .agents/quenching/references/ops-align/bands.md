# Ops finding disposition bands

<!-- rules -->

The ops finding codes, their disposition bands and the router, registry and
entry-point-specific closures. The common axis is defined in
[`front-align/mold.md`](.agents/quenching/references/front-align/mold.md) §Disposition bands.

## Mechanical findings

The align may close mechanical findings in the same pass. It regenerates the registry from the
inventory, preserving authored text outside the generated block, and re-runs the verifier.

| Code | Closure |
| --- | --- |
| `op-undocumented` | `ops_write(verb="registry", write=true)` |
| `op-registry-stale` | `ops_write(verb="registry", write=true)` |

## Structural findings

The align may apply structural findings after the one plan authorization. It makes one bounded
edit per affected entry point, then re-runs `ops_read(verb="doctor")` before reporting the result.

| Code | Closure |
| --- | --- |
| `op-adhoc-root` | Move root resolution to the shared bootstrap module. |
| `op-untyped-exit` | Return the entry point's typed exit status from its `__main__` path. |
| `op-no-router` | Establish the one declared canonical router, after both configuration paths resolve. |

## Unconfigured operations roots

Configuration is a prerequisite for the inventory. When either
`opsRoot` or `router` is absent from `.agents/quenching.json` (or the legacy `.claude/quenching.json`), `ops_read(verb="doctor")` refuses with
`op-config-missing`, names both required keys and exits `2`. The align reports that refusal and
stops after the probe, and the refusal is not an `op-no-router` finding.

Once both paths are declared and readable, an absent canonical router is an `op-no-router`
structural finding. Its repair establishes exactly one router under the run's authorization and
then re-runs the probe.

## Judgement findings

The align reports each judgement finding with its evidence and the command that can close it for
the target, so the owner can act on it.

| Code | Evidence to report | Closing command to name |
| --- | --- | --- |
| `op-unarmed-write` | The entry point reaches a write-capable session or client without a preview and explicit arming decision. | The target owner's reviewed entry-point change, or `/quenching-components entrypoint-new` when the entry point is being reminted. |
| `op-disabled-check` | The commented verification call, its entry-point control-flow location, and the choice to re-enable or explicitly declare it off. | The target owner's reviewed verification change, or `/quenching-components entrypoint-new` when the entry point is being reminted. |
| `op-orphan` | The entry point's path, lifecycle declaration, and why it is not reachable from the canonical router. | The target owner's reviewed router, lifecycle, or archive change, or `/quenching-components entrypoint-new` when the entry point is being reminted. |
| `op-registry-malformed` | The registry path and the refusal message (duplicated generated zone, unpaired markers or invalid UTF-8). `ops_write(verb="registry", write=true)` refuses it, so no regeneration closes it. | The target owner's reviewed repair of the registry file, then `ops_write(verb="registry", write=true)`. |
| `op-unreadable-script` | The script's path: it cannot be read or parsed as Python, so no other check analysed it. | The target owner's reviewed repair or removal of the script. |

The command named in this table is a hand-off for the owner. A
judgement finding remains open until its owner has made and verified the operational decision.

## The complete mapping

The ten codes have one and only one disposition:

| Band | Codes |
| --- | --- |
| Mechanical | `op-undocumented`, `op-registry-stale` |
| Structural | `op-adhoc-root`, `op-untyped-exit`, `op-no-router` |
| Judgement | `op-unarmed-write`, `op-disabled-check`, `op-orphan`, `op-registry-malformed`, `op-unreadable-script` |

<!-- rationale -->

Registry rows and shared bootstrap wiring have deterministic repairs; arming a write, restoring a
disabled check, or declaring an entry point dead changes operational risk and stays with the human
who owns it.
