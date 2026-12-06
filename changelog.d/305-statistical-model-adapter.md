A statistical-model adapter: `adapter = "logit"` fits a binomial GLM with a logit link on numpy (the new `glm` extra)
and follows the same train, evaluate, predict, save and load contract as `sklearn`. Its artifact carries
`coefficients.csv` (estimate, standard error, Wald z, p-value and confidence interval per term), so every training
run logs the coefficient table. Separated, collinear or non-converging data are refused. See
[Models](docs/how-to/models.md#a-statistical-model-with-a-coefficient-table).
