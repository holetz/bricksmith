Both monitors can write a versioned serving layer at the end of each run (`serving: true`): four small tables per
monitor — latest status, open alerts with their latest action, a series index and incidents — replaced from the
existing views, so counts match them, each row carrying `serving_version`, `run_id` and `served_at`. The operations
read them with `serving=True` (`bricksmith app --serving`) and gain `incidents` and `series_index`.
