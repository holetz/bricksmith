---
type: standard
title: "Binning and WoE"
description: "How to decide when to encode variables with weight of evidence, and which bins to accept"
resource: "src/bricksmith/mlops/selection/**"
tags: [modeling, binning, woe, iv]
audience: both
authority: background
maintainer: project
timestamp: "2026-12-24T20:30:00-03:00"
---

# Binning and WoE

**Default: use weight of evidence (WoE) when the model is a logistic regression that must be read as a scorecard, or
when missing values carry information. Otherwise keep the variable continuous.** Binning discards information inside
each bin and spends degrees of freedom that the coefficient table does not show.

## Choose

| Situation | Prefer |
| --- | --- |
| Points per range must be published or explained | WoE |
| Missing means something, for example "no history" | WoE, with missing in its own group |
| Clear non-monotone effect, linear model | WoE without a monotone constraint, or a spline |
| Smooth effect and enough events | The continuous variable, transformed if skewed |
| Tree ensemble | Raw values; the trees make their own splits |
| Categories with many levels | Group by meaning first, then WoE |

## Rules

- **Fit bins and WoE on training only**, then apply them unchanged everywhere else. Under cross-validation, refit them
  inside each fold.
- **Require events in every bin.** A common starting point is at least 5% of the rows, and both classes present. Merge
  a sparse bin with the neighbor that makes business sense.
- **Force monotonicity only with a reason.** If the raw event rate is clearly U-shaped, a monotone fit hides it.
- **A strange bin is a question.** Trace a reversal to its cause (a policy, a product, a data error) before you merge
  it away.
- **Check the order out-of-time.** Bins whose event rates swap order between training and out-of-time are too fine.
- **IV ranks variables; it does not prove them.** Usual reading: below 0.02 weak, above 0.5 suspicious enough to check
  for a leak. IV grows with the number of bins, so compare variables binned the same way.
- **Name the missing groups.** "Not applicable", "not collected" and "failed to load" are different facts. Only the
  first is safe to treat as a stable signal.

## Check the signs

bricksmith uses `WoE = ln(share of non-events / share of events)`, so a **higher WoE means lower risk**. In a
model of the event, every WoE coefficient should therefore be **negative**. Alone in a model, a WoE variable has a
coefficient of exactly -1 on its training data when no group needed smoothing:

```python
import math

groups = {"low": (10, 190), "mid": (30, 170), "high": (60, 140)}  # (events, non-events)
events = sum(e for e, _ in groups.values())
non_events = sum(n for _, n in groups.values())
for e, n in groups.values():
    woe = math.log((n / non_events) / (e / events))
    assert math.isclose(math.log(e / n), math.log(events / non_events) - woe)  # intercept - 1 * WoE
```

In the full model, a positive coefficient means the variable reversed its own univariate effect. The usual cause is
collinearity: drop or combine variables, and do not keep it for a small gain in Gini.

## In bricksmith

[Feature selection](../../how-to/feature-selection.md) fits the bins and WoE on the development window and applies
them with `apply_woe`. Know what it does **not** do:

- It enforces no minimum size per bin. The `events` and `non_events` of each group are in `woe.json`: read them.
- `"binning": "monotone"` takes its direction from the data. Compare it with the direction you expect. The declared
  `expected_signs` drop a mismatch.
- `smoothing` (0.5) keeps a group without events or non-events finite. The WoE of such a group is mostly the smoothing
  constant: merge the group instead of trusting it.
- An unseen bin gets WoE 0, which means average risk. Watch its volume in production.

## Record

- The bin table of every final variable: range, rows, events, event rate, WoE.
- Every manual merge and its reason.
- The event-rate order of the bins, training against out-of-time.

## Ask, never assume

The meaning of each missing value, the expected direction of each variable, and any range fixed by policy.

## References

- Siddiqi (2017), *Intelligent Credit Scoring*, 2nd edition, Wiley. Source of the customary IV and bin-size readings,
  which are conventions rather than statistical tests.
