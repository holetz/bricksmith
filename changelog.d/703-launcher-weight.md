`scripts/verify_affected.sh` now counts a test file that starts the project's real launcher as 50 of its 150 files, so a
selection with more than 3 of them exits 20 and is left to the pull request's CI instead of running past a time limit.
The files are found from what they use, by `scripts/launcher_tests.py`.
