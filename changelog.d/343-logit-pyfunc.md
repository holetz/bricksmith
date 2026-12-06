Logit models register and score as MLflow pyfunc models: with mlflow installed, the `logit` adapter's artifact is
also a `python_function` model with a signature and a self-contained loader, so a registered version loads through
`mlflow.pyfunc.load_model` and scores Spark DataFrames through `mlflow.pyfunc.spark_udf`. `predict_in_subprocess`
takes the adapter name (`adapter="logit"`), and the fresh-process worker refuses an artifact trained with another
adapter. See [Models](docs/how-to/models.md#register-and-score-a-logit-model).
