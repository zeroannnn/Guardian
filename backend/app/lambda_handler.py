"""AWS Lambda entry point for the GuardianRack FastAPI backend.

Mangum bridges Lambda Function URL events into ASGI. We force
``lifespan="off"`` because FastAPI's deprecated ``@app.on_event("startup")``
fires on every Mangum lifecycle and Lambda has no startup phase to use it
correctly — ``Base.metadata.create_all`` is run once at module import time
in ``app.main`` instead.

Set as the container image entry point in ``backend/Dockerfile.lambda``::

    CMD ["app.lambda_handler.handler"]
"""
from __future__ import annotations

from mangum import Mangum

from app.main import app


handler = Mangum(app, lifespan="off")
