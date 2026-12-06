The repository gate no longer passes while the offline browser tests skip for a missing Chromium:
`scripts/verify_repo.sh` runs a one-second browser preflight and makes those tests fail with the reason and the fix,
`scripts/setup.sh` installs Chromium's headless shell into Playwright's own cache, and
`BRICKSMITH_SKIP_BROWSER_TESTS=1` is the explicit, announced opt-out. Plain `pytest` runs and CI keep skipping with
the reason.
