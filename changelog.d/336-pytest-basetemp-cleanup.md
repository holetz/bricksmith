Test runs clean up after themselves: each pytest process deletes its own temporary directory, and the per-checkout
root once it is empty, when it finishes, pass or fail. `--basetemp` or `BRICKSMITH_KEEP_PYTEST_TMP=1` keeps the
trees for inspection (see `tests/README.md`).
