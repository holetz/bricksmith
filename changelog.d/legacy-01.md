Model scoring runs on the Spark executors: given a Spark DataFrame, `predict_task` scores batch-wise with `mapInPandas` (the
pinned version is loaded once on the driver, the output is lazy) and `evaluate_task` computes accuracy, AUC, KS, log loss,
positive rate and an optional score-band table with Spark aggregations, equal to the row-based result within 1e-9. Neither
collects the population to the driver; lists of rows keep the driver path. See [Models](docs/how-to/models.md).
