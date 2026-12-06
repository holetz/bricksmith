Windows checkouts: `.gitattributes` keeps the monitoring app's static assets byte for byte as committed (a wheel
built with `core.autocrlf` no longer ships vendored libraries that fail their manifest), and a project's `lib`-like
folder without `__init__.py` is no longer hidden at run time by an installed directory of the same name (pywin32's
`win32/lib`). An existing checkout picks up the attributes once those files are checked out again.
