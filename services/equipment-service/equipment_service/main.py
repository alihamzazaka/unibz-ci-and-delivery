"""equipment-service: the catalogue of items that can be lent, and the availability search.

Container equipment-service; the gateway routes /api/equipment/* here.
Owns: the equipment data, in its own database equipment.db (db.py).
Talks to the loan-service in two ways:
* asynchronously, through RabbitMQ, for data that changes often: loan.* events keep
  booking_copy, the booked dates used by the search (loan_events.py);
* directly, over HTTP, for a rare action that needs an exact answer: removing an item
  asks the loan-service whether it still has loans (loan_client.py).
"""
from contextlib import asynccontextmanager
from datetime import date
from typing import Optional

from fastapi import FastAPI, HTTPException, Path, Query, Request, Response
from opentelemetry import trace
from pydantic import BaseModel, ConfigDict, Field

from . import tracing, loan_client, loan_events
from .db import store

SERVICE = "equipment-service"


class EquipmentIn(BaseModel):
    name: str = Field(min_length=1, examples=["Canon EOS R6"])
    description: str = Field("", examples=["Mirrorless camera with 24-105mm lens"])


class EquipmentPatch(BaseModel):
    """Only the fields that are sent are changed."""
    model_config = ConfigDict(json_schema_extra={"examples": [{"description": "Camera body only"}]})
    name: Optional[str] = Field(None, min_length=1)
    description: Optional[str] = None


class Equipment(EquipmentIn):
    model_config = ConfigDict(json_schema_extra={"examples": [
        {"id": 1, "name": "Canon EOS R6", "description": "Mirrorless camera with 24-105mm lens"}]})
    id: int


class Error(BaseModel):
    """Body of every 404/409/503 error (and of 422 errors raised by business checks)."""
    detail: str


def err(code: int, description: str, example: str) -> dict:
    return {code: {"model": Error, "description": description,
                   "content": {"application/json": {"example": {"detail": example}}}}}


E404 = err(404, "No equipment with this id", "Equipment 7 not found")
E422 = {422: {"description": "Invalid input: missing/ill-typed field, bad date, or end date before start date"}}
EID = Path(description="Equipment id", examples=[1])


@asynccontextmanager
async def lifespan(app: FastAPI):
    store.init()
    app.state.consumer = loan_events.start_consumer(store)
    yield
    if app.state.consumer:
        app.state.consumer.stop()
    tracing.flush()                               # send the last spans to Jaeger


app = FastAPI(
    title="Equipment Lending - Equipment service",
    version="3.0.0",
    description=(
        "Manage the equipment that can be lent and search what is available in a date range.\n\n"
        "* Reached through the gateway under `/api` (e.g. `GET /api/equipment`).\n"
        "* Dates are ISO `YYYY-MM-DD`; ranges are inclusive.\n"
        "* Errors return JSON `{\"detail\": \"...\"}`: **404** unknown id, **409** business-rule conflict, "
        "**422** invalid input, **503** the loan-service could not be asked (nothing was changed)."),
    lifespan=lifespan,
    docs_url="/api/docs/equipment",
    redoc_url=None,
    openapi_url="/api/openapi/equipment.json",
    servers=[{"url": "/api", "description": "Gateway"}],
    openapi_tags=[{"name": "equipment", "description": "Items that can be lent"}],
)


@app.middleware("http")
async def tag_response(request: Request, call_next):
    if request.headers.get("X-Request-ID"):          # the gateway's id, searchable in Jaeger
        trace.get_current_span().set_attribute("request.id", request.headers["X-Request-ID"])
    response = await call_next(request)
    response.headers["X-Service"] = SERVICE        # shows which container answered
    if trace_id := tracing.current_trace_id():
        response.headers["X-Trace-ID"] = trace_id  # open it in Jaeger: http://localhost:16686/trace/<id>
    return response


tracing.instrument(app)   # after the middleware above, so it runs inside the request's span


# internal: Docker's healthcheck; the gateway does not route it
@app.get("/health", include_in_schema=False)
def health():
    consumer = getattr(app.state, "consumer", None)
    broker = "disabled" if consumer is None else "connected" if consumer.connected else "reconnecting"
    return {"status": "ok", "service": SERVICE, "broker": broker}


COLUMNS = "id, name, description"
EQUIPMENT_JSON = "json_object(" + ", ".join(f"'{c}', {c}" for c in COLUMNS.split(", ")) + ")"   # see _json_list


def _json_list(conn, query: str, params: tuple = ()) -> Response:
    """The items the query finds, as the JSON list the API answers, built by SQLite as one value.
    Python's sqlite3 lets go of the interpreter lock (GIL) and takes it back for every row it reads;
    these lists are the most frequent requests, and with dozens of request threads waiting for that
    lock, reading row by row made them slow under load (checkpoint 8, documentation/performance.md)."""
    body = conn.execute(f"SELECT json_group_array({EQUIPMENT_JSON} ORDER BY id) FROM ({query})", params).fetchone()[0]
    return Response(body, media_type="application/json")


def _equipment_or_404(conn, eid: int):
    row = conn.execute(f"SELECT {COLUMNS} FROM equipment WHERE id = ?", (eid,)).fetchone()
    if not row:
        raise HTTPException(404, f"Equipment {eid} not found")
    return dict(row)


@app.get("/equipment", response_model=list[Equipment], tags=["equipment"], summary="List equipment")
def list_equipment():
    with store.connect() as conn:
        return _json_list(conn, "SELECT * FROM equipment ORDER BY id")


@app.get("/equipment/search", response_model=list[Equipment], tags=["equipment"],
         summary="Equipment available for the whole date range",
         description="Uses this service's copy of the booked dates (updated by loan events through RabbitMQ), "
                     "so it keeps working while the loan-service is down; a loan made a moment ago may not "
                     "be included yet.",
         responses={**E422})
def search_equipment(
    date_from: date = Query(..., alias="from", description="Start of the range (inclusive)", examples=["2027-01-12"]),
    date_to: date = Query(..., alias="to", description="End of the range (inclusive)", examples=["2027-01-13"]),
):
    if date_to < date_from:
        raise HTTPException(422, "'to' must be on or after 'from'")
    with store.connect() as conn:
        return _json_list(conn, """SELECT * FROM equipment e WHERE NOT EXISTS (
                 SELECT 1 FROM booking_copy b WHERE b.equipment_id = e.id AND b.status = 'active'
                   AND b.date_from <= ? AND ? <= b.date_to)
               ORDER BY e.id""", (date_to.isoformat(), date_from.isoformat()))


@app.get("/equipment/{eid}", response_model=Equipment, tags=["equipment"], summary="Get one item",
         responses={**E404})
def get_equipment(eid: int = EID):
    with store.connect() as conn:
        return _equipment_or_404(conn, eid)


@app.post("/equipment", response_model=Equipment, status_code=201, tags=["equipment"], summary="Add equipment",
          responses={**E422})
def add_equipment(body: EquipmentIn):
    with store.transaction() as conn:
        cur = conn.execute("INSERT INTO equipment (name, description) VALUES (?, ?)", (body.name, body.description))
        return _equipment_or_404(conn, cur.lastrowid)


@app.patch("/equipment/{eid}", response_model=Equipment, tags=["equipment"], summary="Update equipment",
           responses={**E404, **E422})
def update_equipment(body: EquipmentPatch, eid: int = EID):
    with store.transaction() as conn:
        item = _equipment_or_404(conn, eid)
        item.update(body.model_dump(exclude_none=True))
        conn.execute("UPDATE equipment SET name = ?, description = ? WHERE id = ?",
                     (item["name"], item["description"], eid))
        return item


@app.delete("/equipment/{eid}", status_code=204, tags=["equipment"], summary="Remove equipment",
            description="Asks the loan-service directly whether the item has active or upcoming loans; if not, "
                        "its loan history is removed there and the item here.",
            responses={**E404,
                       **err(409, "The item has active or upcoming loans",
                             "Equipment 1 has 1 active/upcoming loan(s); cancel them first"),
                       **err(503, "The loan-service could not be asked; nothing was removed",
                             "The loan service is unavailable, so it is unknown whether equipment 1 has "
                             "loans. Nothing was removed; try again later.")})
def remove_equipment(request: Request, eid: int = EID):
    with store.connect() as conn:
        _equipment_or_404(conn, eid)
    try:
        loan_client.release_equipment(eid, request.headers.get("X-Request-ID"))
    except loan_client.HasLoans as exc:
        raise HTTPException(409, str(exc))
    except loan_client.Unavailable:
        raise HTTPException(503, f"The loan service is unavailable, so it is unknown whether equipment {eid} "
                                 "has loans. Nothing was removed; try again later.")
    with store.transaction() as conn:
        conn.execute("DELETE FROM equipment WHERE id = ?", (eid,))
    return Response(status_code=204)
