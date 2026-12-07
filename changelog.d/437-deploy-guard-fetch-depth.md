The template's `deploy.yml` now passes the deploy guard on a protected target: it saves the plan to
`$RUNNER_TEMP/deploy-plan.json`, outside the checkout, and checks out the full history so the guard can prove the
deployed revision is an ancestor of the head. The rendered `.gitignore` ignores a `deploy-plan.json` saved locally.
Run `copier update` to take the fix. See [CI recipes](docs/how-to/template.md#ci-recipes).
