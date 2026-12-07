A self-contained HTML report builder with a sensitive-column barrier. `bricksmith.reports` renders tables and inline-SVG
charts into one offline file (no script, no external asset) and binds every column to registry columns; a source
classified sensitive, unclassified, unknown to the registry or unbound is refused, and nothing is written, unless a
recorded `[[decision]]` with a reason, author and expiry releases it. Released sources are listed in the file itself.
See [HTML reports](docs/how-to/html-reports.md).
