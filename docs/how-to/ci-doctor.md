---
type: how-to
title: "CI doctor"
description: "How to ask GitHub whether the checks of the pull-request gate are required on the protected branch with bricksmith ci doctor, and how to read its three verdicts."
resource: "src/bricksmith/ci/**"
timestamp: "2026-12-06T21:00:00-03:00"
audience: both
authority: current
---

# CI doctor

A gate that is not required protects nothing: the [pull-request recipe](template.md#ci-recipes) can run green on every
change while the hosting provider still lets a pull request merge without it. `bricksmith ci doctor` asks the provider
whether the checks are **required** on the protected branch and reports the gap. It only reads; it never changes a
provider setting.

```bash
export GITHUB_TOKEN=...                       # or GH_TOKEN; read access is enough for rulesets
uv run bricksmith ci doctor                   # repository from origin, default branch, check "checks"
uv run bricksmith ci doctor --json --repo acme/data --branch main --check checks --check lint
```

GitHub is the only provider. `--repo` defaults to `origin` when it is a github.com remote; any other remote is
`not_verified`. `--branch` defaults to the repository's default branch, and each `--check` names a check run that must
be required (default `checks`, the job of the recipe's `pull-request.yml`). `--api-url` points at another GitHub API
host and must be `https`. The token is read only from `GITHUB_TOKEN` or `GH_TOKEN`, is sent only to that host (a redirect
is never followed) and is never printed.

## Verdicts

| Verdict | Meaning | Exit |
| --- | --- | --- |
| `enforced` | every expected check is required by the branch's rules or its classic protection | `0` |
| `not_enforced` | the provider answered and at least one expected check is not required; the report lists them | `4` |
| `not_verified` | the baseline could not be read (no access, network error, unexpected answer, not GitHub); the report gives the reason | `3` |

"Not verified" is never read as passed. Rulesets are read with read access; classic branch protection needs a token with
repository administration read access, so without it the verdict is `not_verified` unless the rulesets already cover
every expected check. `--json` prints `verdict`, `repo`, `branch`, `expected`, `required`, `missing` and `reason`.
