The `extras` CI job now fails when its unit tests fail: the pytest step runs under `shell: bash` (`-eo pipefail`), so `| tee` no longer masks the exit status, and a contract test pins it.
