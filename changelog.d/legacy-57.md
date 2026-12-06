The portal gains a **BI** panel (Data section): the AI/BI (Lakeview) dashboards the project declares in `[portal.bi]`
with owner, last update and the freshness of their source tables (`fresh`, `stale`, `unknown`), and an optional
`SemanticModelRefresh` provider protocol with a Power BI REST implementation (`[portal.bi.semantic]`; the service
principal's secret from an environment variable or a secret scope) showing refresh history and a **Refresh now**
write for the operator role, where an already-running refresh (409) is a warning. A stale source or a failed refresh
puts the panel in `attention` and in the inbox. See [BI screen](docs/how-to/portal-bi.md).
