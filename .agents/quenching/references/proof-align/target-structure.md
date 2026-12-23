# Proof front target structure

<!-- rules -->

A proof align reads this file to decide the target root, the required
bootstrap files and the recommended layer directories.

## 1. One declared proof root

An adopting repository has one proof root, `tests/` by default. A different root is valid only
when the repository declares it unambiguously in the proof configuration or harness. The align
reports an absent or ambiguous root.

## 2. The canonical tree

The recommended proof tree is:

```text
tests/
├── README.md             # generated scope, layers and gate record
├── conftest.py           # thin bootstrap and shared registration only
├── fixtures/             # fixtures reused by more than one test module
├── unit/                 # isolated functions and classes
├── contract/             # repository-facing interfaces and schemas
├── data/                 # optional; only when the repo declares a data boundary
└── integration/          # sessions, services and external boundaries
```

`unit`, `contract`, `data` and `integration` are recommended names. A target may use another name when its proof
contract declares the layer's meaning and its collector derives one stable marker from it.

The `data/` directory is conditional. It exists when the target declares data transformations,
data products or a comparable data boundary; otherwise its absence is conformant. An empty declared layer is judged by the layer contract.

## 3. Root files

`tests/README.md` is the generated front door. It records the measured source roots, declared
layers, fixture reach, gate command and any conditional layer that is not applicable. Authored
scope and rationale remain outside its generated zone.

`tests/conftest.py` is the thin bootstrap. It may register the collector, stable test-wide
configuration and fixtures whose ownership is genuinely suite-wide. Layer-specific tests and the shared fixture library live elsewhere.

`tests/fixtures/` contains only reusable fixtures. A fixture used by one module remains beside
that module; the shared library holds the reused ones.

## 4. Layer placement

Each test module is placed in exactly one layer directory. A test that crosses a boundary is
classified by the contract it asserts, while its fixture reach is declared independently. The
collector projects the directory into the runner marker; authors do not maintain a second layer
label by hand.

## 5. CI boundary

The CI workflow may live outside `tests/`, but it invokes the proof gate declared by the generated
README and preserves the same measured roots, layer collection and order check. A workflow consumes this front.

<!-- rationale -->

The generated README is the front door because the source of truth is distributed between the
tree, the measured roots and the gate command. The root bootstrap stays thin so a fixture's reach and
a layer's meaning stay visible where they are used, and CI stays outside the root because execution
policy belongs to the repository's delivery system.
