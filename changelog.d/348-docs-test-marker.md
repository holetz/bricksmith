Test selection: the tests that guard the repository's own documentation carry a `docs` pytest marker, so a docs-only
task verifies with `uv run pytest tests/unit -q -m docs` instead of a `-k` substring that also started the Docker
PostgreSQL test, and that test's fixture now waits until the server answers `SELECT 1` (up to 180 s, stopping early
when the container exits) instead of failing on a slow startup.
