The basetemp hook contract test no longer leaves an empty `bricksmith-pytest-*` root in the real system temp on every
run: it points `tempfile.tempdir` under its own `tmp_path`, cleans with `remove_session_basetemp` and asserts no root
is left behind.
