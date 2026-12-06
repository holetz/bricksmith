CI installs Playwright's Chromium headless shell in the `checks` job and runs the tests with
`BRICKSMITH_REQUIRE_BROWSER=1`, so the offline portal and app browser tests run in CI and a missing browser fails the
job instead of skipping them.
