The monitoring workspace shows the latest reading, whole and as measured. A series longer than 5,000 points now keeps its
newest whole periods instead of its oldest, and the page, the API (`cut`) and `stability series` say where it starts. A
refresh also reads the picked entity, a failed read says "not read" instead of zero or a good-news message, numbers keep the
digits that tell them apart from their limits, only a green light reads "inside green", and calendar dates no longer move
with the time zone. A custom operations object given to the monitoring app now needs `read_series(name, **filters)`: without
it the series route answers `501`. See [How a reading is shown](docs/how-to/monitoring-app.md#how-a-reading-is-shown).
