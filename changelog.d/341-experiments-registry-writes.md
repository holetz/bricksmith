**Registry on experiment writes**: `experiment run --apply` now loads the project's column registry into its Spark
backend, like `run apply` and `model train --apply`, so isolated experiment writes run the registry checks and get
its comments and properties, matched by the task's logical output name. `[registry] writes = false` opts out.
