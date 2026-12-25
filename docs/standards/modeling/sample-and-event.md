---
type: standard
title: "Sample and event design"
description: "How to define the event, its horizon and the development samples, and what to check for leakage and sample size"
resource: "src/bricksmith/mlops/stages/**"
tags: [modeling, samples, label, leakage]
audience: both
authority: background
maintainer: project
timestamp: "2026-12-24T20:30:00-03:00"
---

# Sample and event design

Errors here survive every later step: a leaking variable or an immature label gives good metrics and a useless model.
Settle this page before looking at any variable.

## Defaults

| Decision | Default | Leave it when |
| --- | --- | --- |
| Event | One observable fact, over a fixed forward window, that the decision can act on | The policy already fixes a definition: use that one |
| Horizon | The shortest window by which most events have appeared | The use of the score fixes it, for example a one-year probability |
| Validation | Out-of-time, on closings after training | Never drop it; add a random holdout when training closings must also be tested |
| Training window | Recent closings that cover at least one full seasonal cycle | An older regime is no longer representative, or events are too few |
| Indeterminate cases | Keep them in the population and report their share | They are excluded from training by a named, justified rule |

## Rules

- **Choose the horizon from a maturity curve.** Plot the cumulative event rate by periods since observation, per
  cohort. Pick the point where it flattens, and record the share of events that arrive later.
- **Only use what was known at the closing.** For each variable, ask when the value became available, not which date
  it describes. Variables written by collection, cancellation or the event itself are the usual leaks.
- **Treat a surprisingly strong variable as a leak until proven otherwise.** Trace its origin before celebrating.
- **Match the population to the decision.** Train on cases that will really be scored. Each exclusion must also be
  computable at scoring time.
- **Repeated entities are not independent.** One customer over twelve closings is not twelve customers. Report distinct
  entities and distinct events, and keep an entity out of both sides of a random split when you claim generalization
  to new entities. The declared `split` hashes entity **and** closing, so it does not separate entities.
- **Look at the out-of-time sample once.** If its result changes the model, it has become a validation sample: say so,
  and reserve a later window.

## Is the sample large enough?

Count **events**, not rows, and count every **candidate** parameter (each dummy or bin), not only the ones kept. "Ten
events per parameter" is a weak rule of thumb; Riley et al. (2020) give criteria based on the expected fit and
overfitting. The simplest one is the rows needed to estimate the overall event rate within a margin:

```python
def rows_for_rate(rate, margin, z=1.96):
    """Rows needed to estimate an event rate within +/- margin (independent rows)."""
    return (z / margin) ** 2 * rate * (1 - rate)


assert round(rows_for_rate(0.02, 0.005)) == 3012  # about 60 events
```

This is a floor, not a target: it says nothing about ranking or about overfitting.

## What bricksmith already refuses

[Model development stages](../../how-to/model-development.md) refuses an out-of-time window that starts on or before
the last training closing, a label that matures after `as_of`, missing or repeated labels, and overlapping train and
test windows without a `split`. It cannot see a leaking variable, a poor event definition or an unrepresentative window.

[Feature selection](../../how-to/feature-selection.md) itself reads the out-of-time window you give it: the stability
step compares distributions without labels, and the optional `multivariate` step measures importance on its labels.
With `multivariate` on, keep a later window outside the selection for the final evaluation.

## Record

- The event definition in words, the horizon and the maturity curve behind it.
- Rows, distinct entities and events per sample and closing.
- The exclusion composition, and the reason for each rule.
- For each variable at risk of leaking, when its value becomes available.

## Ask, never assume

The approved event definition, the decision the score supports, the treatment of indeterminate cases, and known policy
or product changes inside the window.

## References

- Riley et al. (2020), "Calculating the sample size required for developing a clinical prediction model", *BMJ*
  368:m441.
- Kaufman, Rosset, Perlich and Stitelman (2012), "Leakage in Data Mining: Formulation, Detection, and Avoidance",
  *ACM TKDD* 6(4).
