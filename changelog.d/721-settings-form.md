**Fixed**: the settings form of the monitoring app no longer sends `null` for a number left empty, and typing the metric
or the rule id no longer erases what was typed in the fields or in the JSON. The history lists the newest 200 changes
even when many share one instant, and says "not judged" for `null` limits.
