# /quenching-git pr-create — step 1, confirm the route exists, and resolve the base

```text
specs_read(verb="config", fields=["provider"])
components_read(verb="read", path=".agents/quenching/references/git/conventions.md", sections=["§The declared-directive layer"])
git_read(verb="conventions")   # `config.prTitle`, `config.prBody`
git_read(verb="state")   # `remotes`: every remote and its URL
git_read(verb="base")
git_read(verb="pr_probe")   # the provider's read-only probe: exit 0 route, exit 1 `reason`
```
Confirm the selected remote's host matches the configured provider; under an SSH alias the host names
none, and the `provider` of `specs_read(verb="config")` stands for it. A missing/mismatched origin,
`NO-ROUTE`, or a probe exiting 1 (`no-route`, `unauthenticated`) → say plainly there is no PR route
here and stop, with the key the probe's `message` names.
`git_read(verb="base")` supplies the base and `isDefault`: the integration branch when
`shared.git.integrationBranch` is declared (`flow: integration`), else the primary. With a spec id,
the spec's own `branch.base` record wins over it — write-once, so a spec cut before a flow change
still targets the branch it was cut from. Under `flow: integration` a PR into `releaseBranch` is this
flow's only when `branch.base` names it (a `hotfix/` branch, cut from the primary); from any other
branch it is `/quenching-git promote`'s, never this flow's.
