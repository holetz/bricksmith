**Added**: Monitoring shows how fast alerts are answered, how many periods are behind schedule and one queue of alerts
across datasets. The overview of Stability and of Model monitoring has the median days to the first decision over the last
90 days, with the number of alerts behind it. Stability also has the periods late or missing in the last run of the datasets
that declare a cadence. The new **Alerts** tab of each overview (`~alerts`) is the queue of every dataset or model, with the
filters, shortcuts and decisions of the queue of one. New columns: `first_seen_at` in `stability_alerts` and `cadence` in
`stability_runs`. A table gains them on its next run and no stored row changes, so both figures say that they start then, and
an alert stored before stays out of the median. If you create the views by hand, run the monitor once first. The operations of
both monitors have `response`, `read_actions`, `read_series_index` and `latest_decisions`, and the stability ones
have `behind`. An operations object of your own may lack them.
