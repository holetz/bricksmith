"""Power BI delivery: versioned report artifacts, report publish and a wait-for-refresh helper for job tasks.

Standard library only and never imported by ``bricksmith`` itself. :mod:`bricksmith.powerbi.artifacts` keeps every
published report file as an immutable version; :mod:`bricksmith.powerbi.publish` plans or performs an upload with a
service principal; :mod:`bricksmith.powerbi.refresh` triggers a semantic model refresh and waits for its final state.
"""
