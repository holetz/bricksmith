`documents check` now resolves an analysis record's cited tests structurally: the file must be a test file
(`test_*.py` or `*_test.py`), the name a `test*` function, and each cited class must exist and contain it. A helper,
a non-test file or a missing class is reported (`test-not-a-test`, `test-missing`) instead of passing as verified.
See [Documents](docs/how-to/documents.md).
