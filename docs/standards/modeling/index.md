# Modeling standards

- [Sample and event design](sample-and-event.md) — define the event, the horizon and the samples before any variable.
- [Logistic regression or trees](model-family.md) — pick the model family from constraints and a measured gain.
- [Binning and WoE](binning-and-woe.md) — decide when to encode with weight of evidence, and check the bins.
- [Imbalance and calibration](imbalance-and-calibration.md) — handle rare events without breaking the probabilities.
- [Rejects and low-default portfolios](rejects-and-low-default.md) — what to do when outcomes are missing or almost absent.

These pages guide **choices**; they do not teach the techniques. Each one states a default, when to leave it, what to
check and what to record. They are proposals (`authority: background`) until real studies confirm them.

How they combine with the rest:

1. **The framework refuses** what can be checked, such as an out-of-time window that overlaps training. A page says
   so where it applies, and never restates it as advice.
2. **The page guides** what needs judgment.
3. **The project decides.** A project's own policy overrides a page. Materiality, risk appetite, cut-offs and approved
   event definitions belong to the project, never here.

For an AI assistant: name the page you followed, state any departure with its reason, and ask for every value listed
under "Ask, never assume". A number on these pages is a starting point, not a requirement.
