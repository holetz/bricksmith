### 3b. Load what THIS pass needs
Load in one turn the stages' sections and the union of the spec sections the pass reads or writes:

```text
components_read(verb="read", path=".agents/quenching/references/specs-develop/questions.md", sections=["§Compose", "§Approval"])   # + "§Refine", "§Discoveries" where they run
specs_read(verb="section", spec=<id>, headings=["Problem", "Design", …])
```

| Stage | Spec sections it reads or writes |
| --- | --- |
| discoveries | `## Discoveries` |
| compose | `## Problem` `## Design`, plus every heading `ready.missing` or `ready.malformed` named in step 2, plus `## Impact` `## Tasks` where step 3d runs |
| refine | `## Problem` `## Proposal` `## Design` `## Alternatives Considered` `## Risks` `## Impact` `## Tasks` |
| approval | `## Proposal` `## Impact` `## Risks` |

An absent heading comes back as `(## X is absent)` with exit 1: the same gap `ready` reported.

Compose and refine also read the `/docs/standards/` files this spec's `## Impact` declares and
`/docs/glossary.md`, both binding on wording. Read them by section, per
[align/evidence-doctrine.md](.agents/quenching/references/align/evidence-doctrine.md)
§1. Extract the aggregate; never paste the raw dump and §2. Section-address any markdown — a target's `/docs/` included.
Without an OKF bundle (`/docs/index.md` with `okf_version`), skip them.
**Done when:** every stage's section, the union of spec sections and the declared docs are in hand.
