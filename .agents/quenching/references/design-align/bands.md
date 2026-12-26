# Design finding disposition bands

<!-- rules -->

Design's finding codes and closures. The common disposition axis is defined in
[`front-align/mold.md`](.agents/quenching/references/front-align/mold.md) §Disposition bands.

## Mechanical findings

`design-generated-missing` is mechanical only after the source arbitration gate is settled and the
DTCG source remains the winner. The bounded closure is `design_write(verb="build")`; the align then runs
`design_read(verb="doctor")`. `build` refuses, writing nothing, over a file without the generated
notice: an external `DESIGN.md` is given up only by the owner's `--design-winner` choice on `align`.

## Structural findings

There are none: correcting a token, product fact, visual value, asset declaration, contrast
policy, non-web scope or source winner changes a design decision, so those findings stay judgement.

## Judgement findings

The following design findings require the owner command named in the table:

| Code(s) | Evidence to report | Closing command to name |
| --- | --- | --- |
| `design-front-absent`, `design-source-unreadable`, `design-build-refusal` | missing, unreadable or unbuildable DTCG source and the exact refusal | the owner's reviewed source installation or `/quenching-align design` |
| `design-generated-drift` | projection path and byte-level difference, plus whether an external proposal exists | `/quenching-align design` with the owner's `--design-winner import` or `--design-winner build` choice |
| `design-import-diff`, `design-import-skipped` | portable values that differ and richer values that cannot round-trip | the owner's reviewed import decision, then `design_write(verb="import")` when accepted |
| `design-dtcg-schema`, `design-extension-missing`, `design-extension-field`, `design-external-version`, `design-product-version`, `design-dtcg-shape`, `design-token-empty`, `design-token-value`, `design-token-reference` | source path and invalid DTCG or extension field | the owner's reviewed `.design/tokens.json` change, then `/quenching-align design` |
| `design-components-shape`, `design-component-shape`, `design-component-property`, `design-component-reference` | component name/property and the unsupported or missing reference | the owner's reviewed component extension or projection change |
| `design-asset-orphan`, `design-asset-manifest`, `design-asset-variant-missing` | asset or manifest path, role/orientation evidence and the missing reference/variant | the owner's reviewed asset or manifest change, then `design_read(verb="doctor")` |
| `design-font-metadata`, `design-font-unresolved` | font token, metadata and unresolved asset path | the owner's reviewed font declaration or asset change |
| `design-contrast-policy`, `design-contrast-unmeasurable`, `design-contrast-failure` | contrast policy, pair, measured ratio and required level | the owner's reviewed token or policy change, then `design_read(verb="doctor")` |
| `design-nonweb-scope`, `design-nonweb-literal` | non-web adapter path, literal and declared scope | the owner's reviewed adapter or scope declaration |

`design-align-blocker` and `design-refusal` are refusal states reported as such; product truth, the
source winner, the optional detector and the target's screen-review command stay with the owner.

## The complete mapping

Every current design finding has one disposition:

| Band | Codes |
| --- | --- |
| Mechanical | `design-generated-missing` after source arbitration |
| Structural | none |
| Judgement | every other `design-*` finding listed above |


