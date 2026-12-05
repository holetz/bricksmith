"""The project portal: one shell over the panels of a project's fronts, installed with the ``portal`` extra.

Importing this package loads nothing heavy; :mod:`bricksmith.portal.server` imports FastAPI, and ``bricksmith portal``
(:mod:`bricksmith.portal.cli`) imports it and uvicorn only when the verb runs.
"""
