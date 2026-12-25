---
type: standard
title: "Logistic regression or trees"
description: "How to choose between logistic regression and tree ensembles from constraints and a measured gain"
resource: "src/bricksmith/mlops/adapter.py, src/bricksmith/mlops/glm.py"
tags: [modeling, model-family, logistic, trees]
audience: both
authority: background
maintainer: project
timestamp: "2026-12-24T20:30:00-03:00"
---

# Logistic regression or trees

**Default: fit a logistic regression first, always.** It is the baseline that any other family must beat. Move to
a tree ensemble only when the gain is measured, stable over time and worth its cost.

## Choose

| Situation | Prefer |
| --- | --- |
| Each decision must be explained by a short, fixed list of contributions | Logistic regression, often on [WoE](binning-and-woe.md) |
| Few events for the number of candidate parameters | Logistic regression, penalized |
| Coefficients need tests, intervals or expected signs | Logistic regression, unpenalized |
| Many events, many variables, and interactions nobody can list in advance | Gradient-boosted trees as challenger |
| Trees win only on the training or random test sample | Logistic regression |
| Trees win out-of-time, and one or two interactions explain it | Logistic regression with those interactions, then compare again |

Lessmann et al. (2015) found that several newer classifiers beat logistic regression on credit scoring data. That is
a reason to run the challenger, not evidence about your data.

## Rules

- **Compare like with like.** Same rows, same candidate variables, same out-of-time window, and comparable tuning
  effort. A tuned ensemble against a careless regression proves nothing.
- **Compare the difference with its noise.** Bootstrap the metric difference over **entities**, on the same resamples
  for both models. An interval that includes zero is a tie, and a tie goes to the simpler model.
- **Look at each closing, not only the total.** A gain that comes from one closing is not a gain.
- **Compare calibration too.** Boosted trees often need a calibration step
  ([imbalance and calibration](imbalance-and-calibration.md)).
- **Constrain trees with what you know.** Where the direction of a variable is known, use monotonic constraints.
- **Never tune on the out-of-time sample.** Tune inside training, with folds that respect time.
- **Do not read p-values after automatic selection** as if the variables had been chosen beforehand: they are too
  optimistic. Read coefficient size, sign and stability instead.

## In bricksmith

Both built-in adapters are logistic regressions ([models](../../how-to/models.md)):

| Adapter | Fit | Use it for |
| --- | --- | --- |
| `logit` | Unpenalized, with standard errors, p-values and intervals | Inference and a coefficient table |
| `sklearn` | scikit-learn `LogisticRegression`, L2-penalized with `C = 1.0` unless set | Prediction with many or correlated inputs |

- Both refuse null and non-numeric inputs, so decide how to treat missing values first.
- The L2 penalty depends on the scale of each input. The `sklearn` adapter does not standardize: put inputs on a
  comparable scale first.
- The `logit` errors are Wald errors that assume independent rows. With repeated entities they are too small.
- `logit` refuses separated data. That is a finding about a variable, so look for a leak or a sparse bin before
  switching to a penalized fit to silence it.
- **There is no built-in tree adapter.** A tree challenger is project code. Scoring, evaluation and monitoring read a
  table with a score, and the technical document accepts an estimator with `feature_importances_`.
- [Model evaluation](../../how-to/model-evaluation.md) gives point values per sample and closing. It gives no
  confidence interval, so the bootstrap is also project code.

## Record

- Both models on the same out-of-time sample: discrimination, calibration, and the interval of the difference.
- Variables, parameters and tuning budget of each.
- The reason for the choice in one sentence, including when the simpler model was kept despite a small loss.

## Ask, never assume

The explanation required per decision, the smallest gain worth the extra complexity, scoring latency limits, and any
restriction on model families.

## References

- Lessmann, Baesens, Seow and Thomas (2015), "Benchmarking state-of-the-art classification algorithms for credit
  scoring: An update of research", *European Journal of Operational Research* 247(1), 124–136.
