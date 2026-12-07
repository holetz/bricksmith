`bricksmith registry debt` refuses a preset exception whose `expires` is not an ISO date (`YYYY-MM-DD`) as a validation
error (exit 4) naming the exception, instead of crashing with exit 1; the preset parser now checks `expires` the same way
it checks `since`, so `registry check` and `registry debt` share one refusal.
