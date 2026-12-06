The portal's browser tests wait on observable state instead of wall-clock windows: auto-waiting `expect`
assertions after every action, a shared readiness wait at sign-in (the screen's loading state ended), reduced motion,
one bounded default timeout, server-side effects checked after the response arrives, and the developer's `QUENCHING_CQ`
hidden from the panels. `python -m tests.unit.portal.browser.stress` reruns the package under a CPU-burning load as a
manual proof.
