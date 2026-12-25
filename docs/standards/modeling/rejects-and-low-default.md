---
type: standard
title: "Rejects and low-default portfolios"
description: "How to proceed when outcomes are missing for rejected cases or when a portfolio has almost no events"
resource: "src/bricksmith/mlops/stages/**, src/bricksmith/monitor/credit.py"
tags: [modeling, reject-inference, low-default]
audience: both
authority: background
maintainer: project
timestamp: "2026-12-24T20:30:00-03:00"
---

# Rejects and low-default portfolios

Two different shortages. With **rejects**, the outcome exists for a selected group only. With a **low-default
portfolio**, it is known for everyone but almost never happens. In both, a method cannot create the missing
information: it replaces it with an assumption. Name that assumption.

## Rejected cases

**Default: train on accepted cases, state the limit, and do not infer outcomes for rejects.** Then look for real
evidence.

| Situation | Do |
| --- | --- |
| The score applies only to cases that are already accepted | Nothing: there is no reject problem |
| Few rejects, or a past policy close to random given the variables | Accepted cases only; report the share rejected |
| Accepting a small random share of rejects is possible | Do it: it is the only direct evidence |
| Outcomes of rejects at other lenders are available and allowed | Use them as a proxy, and test the proxy on accepted cases |
| Many rejects, a strict past policy, no outside evidence | Run inference as a **sensitivity analysis**, beside the accepted-only model |

- **Know what each method assumes.** Reweighting assumes that accepted and rejected cases with the same variables
  behave alike. Parcelling assumes a factor by which rejects are worse, and that factor is your choice, not a result.
- **No method can be validated on the accepted cases.** A better Gini there does not show that inference worked.
- **Do not label every reject as an event.** It teaches the model to repeat the old policy.
- **Report the range.** Refit under a mild and a severe assumption. If the decision changes, the assumption is making
  the decision, and its owner must sign it.
- **Watch overrides and policy rules.** A variable that drove past rejections looks weaker among accepted cases than
  it is.

Hand and Henley (1993) argue that inference from the accepted cases alone depends on assumptions that those cases
cannot check. Crook and Banasik (2004) question how much it improves application scoring models in practice.

## Low-default portfolios

**Default: rank with a simple, expert-guided model, and set the level with a conservative bound.** Do not fit a rich
model on a handful of events.

| Situation | Do |
| --- | --- |
| Some events, few variables | A penalized logistic regression with few, pre-chosen variables |
| Similar portfolios with events exist | Pool them, and test whether the pooled ranking holds here |
| Almost no events | Expert ranking, or a ranking against an external rating; then a bound for the level |
| No events at all | A bound only; an estimate of zero is never acceptable |

With no events in `n` independent cases, the largest rate still consistent with the data at a confidence level is:

```python
def zero_event_bound(n, confidence):
    """Upper bound of the event rate after n independent cases without an event."""
    return 1 - (1 - confidence) ** (1 / n)


assert round(zero_event_bound(1000, 0.95), 4) == 0.0030  # near the "rule of three", 3 / n
assert round(zero_event_bound(1000, 0.50), 4) == 0.0007
```

- **The confidence level drives the answer.** The two results above differ by a factor of four on the same data. It is
  a policy choice, so get it from its owner.
- **Keep the grades in order.** Pluto and Tasche (2005) bound each grade using it together with all worse grades, which
  keeps the bounds ordered.
- **Correlation widens the bound.** Events cluster in bad years, so the independent formula is optimistic.
- **Repeated years are not new cases.** The same thousand customers over five years are not five thousand
  independent ones.

## In bricksmith

- There is no built-in reject inference and no low-default estimator. Both are project code.
- Rejects need a place in the population. Keep them as rows with a named [exclusion rule](../../how-to/model-development.md)
  so that their share is measured and monitored. The training ABT drops them.
- The [per-grade tests](../../how-to/model-monitoring.md#credit-model-performance-checks) report
  `insufficient_volume` below `min_expected_events`. In a low-default portfolio, expect that for most grades. Do not
  lower the gate to get a color: no result is the honest result.

## Record

- The acceptance rate by closing, and the policy changes in the window.
- The method, its assumption in one sentence, and the results under at least two assumptions.
- For low defaults: cases, distinct entities, events, confidence level and correlation.

## Ask, never assume

The past acceptance policy, whether a random acceptance test is allowed, the confidence level, and permission to use
outside data.

## References

- Hand and Henley (1993), "Can reject inference ever work?", *IMA Journal of Management Mathematics* 5(1), 45–55.
- Crook and Banasik (2004), "Does reject inference really improve the performance of application scoring models?",
  *Journal of Banking & Finance* 28(4), 857–874.
- Pluto and Tasche (2005), "Estimating Probabilities of Default for Low Default Portfolios", arXiv:cond-mat/0411699.
