Portal summary tests no longer depend on wall-clock timing. `Summaries` takes an injectable `wait_for` (default
`concurrent.futures.wait`, so the 0.25 s and 1.5 s deadlines are unchanged) and the portal tests wait on the panels'
futures instead of racing a real deadline, which made them fail under a loaded machine.
