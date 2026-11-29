"""The monitoring workspace app: a FastAPI app over the monitoring operations, installed with the ``app`` extra.

Importing this package loads nothing heavy; :mod:`bricksmith.app.server` imports FastAPI, and ``bricksmith app``
(:mod:`bricksmith.app.cli`) imports it and uvicorn only when the verb runs.
"""
