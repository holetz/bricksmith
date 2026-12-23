# Ops front target structure

<!-- rules -->

## 1. One declared operations root

An adopting repository has one operations root, `scripts/` by default. A different root is valid
only when the repository declares it unambiguously in the configuration the verifier reads. The
align reports an absent or ambiguous root as a finding.

## 2. The canonical tree

The operations root converges to this shape:

```text
scripts/
├── bootstrap
├── setup
├── update
├── check
├── test
├── deploy
├── registry.md       # generated inventory of reachable entry points
├── <domain>/         # domain packages, never lifecycle folders
│   └── ...
└── _archive/         # entry points whose lifecycle has ended
    └── ...
```

The six normalized names are active entry points when the repository supports them: `bootstrap`,
`setup`, `update`, `check`, `test`, and `deploy`. The tree may contain additional domain entry
points, but each one must still be reachable from the router and named in `registry.md`.

`registry.md` is generated, not hand-maintained. It lists every reachable entry point and its
lifecycle. A stale or absent registry is drift.

## 3. Domain placement

Files under the root are grouped by the domain they own, never by the lifecycle action that invokes
them. A package that serves deployment remains in its domain package when `deploy` calls it; the normalized
entry point is the outer interface, not a second home for domain logic.

## 4. Exactly one canonical router

The repository declares exactly one canonical router for the normalized interface. It is one of:

- a Python `[project.scripts]` console-script declaration;
- a `justfile`; or
- a `Taskfile.yml`.

The router maps normalized names to the domain operations that implement them. A convenience
wrapper may call the router, but it is not a second router and holds no domain logic. The
align reports more than one declared router as a finding and the owner chooses between them.

## 5. Lifecycle placement

An entry point declares one lifecycle state: `active` or `archived`. Active entry points stay in the
canonical tree and are listed in `registry.md`. Archived entry points move under `_archive/` and
remain visible there; they are not reachable through the active router or presented as active in
the registry.

<!-- rationale -->

The same executable file can be an imported domain helper, a one-shot migration, or a public
operation, so root and router are declarations. A generated registry cannot go stale as a second
inventory, and `_archive/` keeps evidence while the active interface stays small.
