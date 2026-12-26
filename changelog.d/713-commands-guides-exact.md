**Fixed**: `run simulate`, `run engine-routing` and `ops calibrate` name a log or plan file they cannot read and the
reason, and exit with 2, where they printed the raw error. A `DATABRICKS_CONFIG_FILE` under the home of a user that does
not exist names the setting and the user.
