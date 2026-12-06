Saved models no longer bundle the working directory's uv project: the `logit` and `sklearn` adapters save with
MLflow's uv detection and uv file logging switched off (`isolated_model_environment`), so a model directory carries
no `uv.lock`, `pyproject.toml` or `.python-version` and its requirements never come from a `uv export` of the
project's lock. The previous values of `MLFLOW_UV_AUTO_DETECT` and `MLFLOW_LOG_UV_FILES` are restored after each save.
