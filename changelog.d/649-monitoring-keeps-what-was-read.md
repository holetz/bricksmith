**Fixed**: Monitoring keeps what it read and compares values on one scale. The alerts stay in the portal's inbox when the
limit proposals cannot be read, and the panel says so. A history of more than 5,000 marks keeps its newest rows instead of
its oldest, and the page, the API (`cut`) and `stability marks` say since when marks were read. The model overview shows a
metric on the scale of its `relative` or `control` limits, with the measured value under it. A model's errors count that
arrives as text is counted, so a model with failing checks no longer reads `ok`. See
[How a reading is shown](docs/how-to/monitoring-app.md#how-a-reading-is-shown).
