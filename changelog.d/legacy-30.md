The monitoring app's page is rebuilt as Preact components with an Apache ECharts chart, vendored as pinned files (no
JavaScript build step, nothing loaded from another origin): status cards over a sortable overview, a tabbed detail
whose state lives in the URL hash, parallel loading with skeletons, a periodic refresh, light and dark themes, readable
labels and local dates. Every write the page offered still posts the same body. `scripts/vendor_app_assets.py` refreshes
and checks the vendored libraries against `static/vendor/manifest.json`, and `playwright` joins the dev dependencies for
the offline browser tests.
