---
type: standard
title: "Imbalance and calibration"
description: "How to handle rare events without distorting the predicted probabilities, and how to calibrate and check them"
resource: "src/bricksmith/mlops/stages/**, src/bricksmith/mlops/evaluation/**, src/bricksmith/monitor/credit.py"
tags: [modeling, imbalance, calibration, sampling]
audience: both
authority: background
maintainer: project
timestamp: "2026-12-24T20:30:00-03:00"
---

# Imbalance and calibration

**Default: do not rebalance.** A low event rate is not a problem in itself; too few **events** is. Fit on the natural
sample, then set the decision threshold from costs. Van den Goorbergh et al. (2022) found that undersampling,
oversampling and SMOTE left the AUC of logistic models no better and strongly overestimated the minority class.

## Choose

| Situation | Do |
| --- | --- |
| "The model predicts no events" | Change the threshold: 0.5 is rarely the right one |
| Too many rows to train on | Sample non-events, keep every event, then correct the probabilities |
| Too few events | Collect more, lengthen the window, or use a simpler, penalized model |
| The score only ranks, and nothing reads it as a probability | Calibration is optional; say so in the document |
| The probability feeds a price, a provision, a limit or a grade | Calibration is mandatory |

## Rules

- **Judge rare events with the right metrics.** Accuracy is useless at a 2% event rate. Report discrimination (KS, AUC),
  precision and recall at the working threshold, and calibration.
- **Evaluate on the natural mix**, never on a rebalanced sample. KS and AUC survive sampling by label, but
  precision, Brier score and calibration do not.
- **Any reweighting moves the probabilities.** Class weights do it just as sampling does. Correct them, or do not call
  the output a probability.
- **Calibrate on data the model did not train on**, and confirm on another sample. Use a shift of the intercept when
  only the level is wrong, Platt scaling when the slope is wrong too, and isotonic regression only with many events.
- **Pick the target level on purpose.** The latest observed rate and a long-run average answer different questions.
- **Read calibration by grade and by closing.** A correct average can hide a grade that is too low and one that is too
  high.

## Correct a sample drawn by label

When a fraction of each class was kept at random, the odds are off by a known factor (King and Zeng, 2001):

```python
def natural_probability(p, keep_events, keep_non_events):
    """Undo the effect of keeping only a fraction of each class on a predicted probability."""
    odds = p / (1 - p) * keep_non_events / keep_events
    return odds / (1 + odds)


# 2% events; keeping 10% of non-events shows the model a rate near 17%
seen = 0.02 / (0.02 + 0.98 * 0.10)
assert round(seen, 3) == 0.169
assert abs(natural_probability(seen, 1.0, 0.10) - 0.02) < 1e-12
```

The correction does not change the ranking, so KS and AUC stay as they were. It is exact for known sampling
fractions. It does not undo synthetic oversampling such as SMOTE.

## In bricksmith

- `stratify` in [model development](../../how-to/model-development.md) samples by label and **does not correct the
  probabilities**. Apply the correction above before writing the score.
- `stratify` applies to **every** labelled sample built with `purpose="training"`, out-of-time included. Build
  the samples you evaluate with `purpose="scoring"` and join the mature label.
- The `sklearn` adapter accepts `class_weight`. Using it means calibrating afterwards, and there is no built-in
  calibration step.
- `prediction` in the built-in adapters cuts at 0.5. For rare events, decide from `score` with your own threshold.
- [Model evaluation](../../how-to/model-evaluation.md) reports `brier`, `ece` and the observed/expected ratio per
  grade. [Credit checks](../../how-to/model-monitoring.md#credit-model-performance-checks) add per-grade tests.
- `ece` and Brier can look excellent when events are rare, because always predicting the average is already close. Read
  the observed/expected ratio beside them.

## Record

- The natural event rate, the sampling fractions or weights, and the correction applied.
- The calibration method, the sample it used and the target level.
- Observed against expected events by grade, before and after calibration.

## Ask, never assume

The cost of each kind of error, whether the score is read as a probability, and the target level.

## References

- van den Goorbergh, van Smeden, Timmerman and Van Calster (2022), "The harm of class imbalance corrections for risk
  prediction models", *JAMIA* 29(9), 1525–1534.
- King and Zeng (2001), "Logistic Regression in Rare Events Data", *Political Analysis* 9(2), 137–163.
- Niculescu-Mizil and Caruana (2005), "Predicting Good Probabilities with Supervised Learning", *ICML*.
