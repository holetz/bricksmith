`scripts/verify_repo.sh` syncs the environment to `uv.lock` (`uv sync --locked`) before any check, so a reused worktree
can no longer pass with a package behind the lock; it removes the optional `remote` group unless
`BRICKSMITH_VERIFY_REMOTE=1`. `scripts/extras_check.py` also checks the bracketed extras of a requirement, such as
`psycopg[binary]`.
