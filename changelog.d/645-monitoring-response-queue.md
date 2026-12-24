**Added**: Monitoring shows how fast alerts are answered, how many periods are behind schedule and one queue of alerts across
datasets. The overview of Stability and of Model monitoring has the median days to the first decision over the last 90 days,
with the number of alerts behind it. Stability also has the periods late or missing in the last run of the datasets that
declare a cadence. The overview of Stability has six figures in one row: the **Alerts** tab counts the open alerts and the
filter lists what is up to date. The new **Alerts** tab of each overview (`~alerts`) is the queue of every dataset or model,
with the filters, shortcuts and decisions of the queue of one. When two portals write a decision on one alert at the same
time, both rows stay and the page says who else decided and which decision counts now (`others` in the answer of the API).
New columns: `first_seen_at` in `stability_alerts` and `cadence` in `stability_runs`. A table gains them on its next run and
no stored row changes, so both figures say that they start then, and an alert stored before stays out of the median. If you
create the views by hand, run the monitor once first. The operations of both monitors have `response`, `read_actions`,
`read_series_index` and `latest_decisions`, and the stability ones have `behind`. An operations object of your own may lack
them.
