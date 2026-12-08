"""Code shared by the microservices: app factory, error model and documentation helpers.

Each service is its own FastAPI application running in its own container, with
its own database (db.py) and a background worker that exchanges events with the
other service through RabbitMQ (messaging.py). The gateway decides which service
answers which URL, so the frontend only ever talks to /api/...
"""
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from pydantic import BaseModel

from . import messaging
from .db import Database


class Error(BaseModel):
    """Body of every 404/409 error (and of 422 errors raised by business checks)."""
    detail: str


def err(code: int, description: str, example: str) -> dict:
    return {code: {"model": Error, "description": description,
                   "content": {"application/json": {"example": {"detail": example}}}}}


E422 = {422: {"description": "Invalid input: missing/ill-typed field, bad date, or end date before start date"}}

COMMON_DESCRIPTION = (
    "\n\n* Reached through the gateway under `/api` (e.g. `GET /api/equipment`).\n"
    "* Dates are ISO `YYYY-MM-DD`; loan ranges are inclusive (a loan ending on the 15th blocks the 15th).\n"
    "* Errors return JSON `{\"detail\": \"...\"}`: **404** unknown id, **409** business-rule conflict, "
    "**422** invalid input."
)


def create_app(name: str, slug: str, title: str, description: str, tags: list[dict], database: Database,
               subscribes: list[str], handle: messaging.Handler) -> FastAPI:
    """Build a service app.

    name       - container/service name, returned in the X-Service header (useful for demos and debugging)
    slug       - its documentation lives at /api/docs/<slug> and /api/openapi/<slug>.json behind the gateway
    database   - the service's own database
    subscribes - routing keys of the other service's events it needs, e.g. ["equipment.*"]
    handle     - updates the local copy from one of those events
    """
    worker: messaging.Worker | None = None

    @asynccontextmanager
    async def lifespan(_app):
        nonlocal worker
        database.init()
        worker = messaging.start_worker(name, database, subscribes, handle)
        yield
        if worker:
            worker.stop()

    app = FastAPI(
        title=title,
        version="2.0.0",
        description=description + COMMON_DESCRIPTION,
        lifespan=lifespan,
        docs_url=f"/api/docs/{slug}",
        redoc_url=None,
        openapi_url=f"/api/openapi/{slug}.json",
        servers=[{"url": "/api", "description": "Gateway"}],
        openapi_tags=tags,
    )

    @app.middleware("http")
    async def tag_response(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Service"] = name
        return response

    # internal: used by Docker's healthcheck inside the container, not routed by the gateway
    @app.get("/health", include_in_schema=False)
    def health():
        broker = "disabled" if worker is None else "connected" if worker.connected else "reconnecting"
        return {"status": "ok", "service": name, "broker": broker, "outbox_pending": messaging.pending(database)}

    return app
