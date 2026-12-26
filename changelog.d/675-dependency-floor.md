**Changed**: the development lock no longer lets a dependency update downgrade Databricks Connect to reach pandas 3
(the `remote` group asks `databricks-connect>=18.3.9,<20`; the `spark` extra keeps `>=17.3,<20`), and several locked
dependencies moved to newer releases.
