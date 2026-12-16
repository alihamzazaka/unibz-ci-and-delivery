"""loan-service: loans of an item for a date range, and the no-overlap rule.

Container loan-service; the gateway routes /api/loans/* here.
Owns: the loans, in its own database loans.db (db.py).
Talks to the equipment-service in two ways:
* asynchronously, through RabbitMQ, for data that changes often: every loan change is
  published as a loan.* event (events.py);
* directly, over HTTP, for data that changes rarely: when a loan is created it asks the
  equipment-service whether the item exists (equipment_client.py), and the
  equipment-service calls DELETE /internal/equipment/{id}/loans before removing an item.
"""
from contextlib import asynccontextmanager
from datetime import date
from typing import Optional

from fastapi import FastAPI, HTTPException, Path, Query, Request, Response
from opentelemetry import trace
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import tracing, equipment_client, events
from .db import store

SERVICE = "loan-service"


class LoanIn(BaseModel):
    equipment_id: int = Field(examples=[1])
    borrower: str = Field("", examples=["alice"])
    date_from: date = Field(description="First day of the loan (inclusive), YYYY-MM-DD", examples=["2027-01-10"])
    date_to: date = Field(description="Last day of the loan (inclusive), YYYY-MM-DD", examples=["2027-01-15"])

    @model_validator(mode="after")
    def check_range(self):
        if self.date_to < self.date_from:
            raise ValueError("date_to must be on or after date_from")
        return self


class LoanPatch(BaseModel):
    """Only the fields that are sent are changed; the new range must not overlap another active loan."""
    model_config = ConfigDict(json_schema_extra={"examples": [{"date_to": "2027-01-12"}]})
    borrower: Optional[str] = None
    date_from: Optional[date] = None
    date_to: Optional[date] = None


class Loan(LoanIn):
    model_config = ConfigDict(json_schema_extra={"examples": [{
        "id": 1, "equipment_id": 1, "borrower": "alice",
        "date_from": "2027-01-10", "date_to": "2027-01-15", "status": "active"}]})
    id: int
    status: str = Field(description="`active` or `cancelled`", examples=["active"])


# a loan as the API shows it (not its version), built as JSON by SQLite: see list_loans
LOAN_JSON = "json_object(" + ", ".join(f"'{f}', {f}" for f in Loan.model_fields) + ")"


class Error(BaseModel):
    """Body of every 404/409/503 error (and of 422 errors raised by business checks)."""
    detail: str


def err(code: int, description: str, example: str) -> dict:
    return {code: {"model": Error, "description": description,
                   "content": {"application/json": {"example": {"detail": example}}}}}


E404_EQ = err(404, "No equipment with this id", "Equipment 7 not found")
E404_LOAN = err(404, "No loan with this id", "Loan 7 not found")
E409_OVERLAP = err(409, "Overlaps another active loan of the same equipment",
                   "Equipment 1 is already loaned in that period (loan 3)")
E422 = {422: {"description": "Invalid input: missing/ill-typed field, bad date, or end date before start date"}}
E503_EQ = err(503, "The equipment-service could not be asked; the loan was not created",
              "The equipment service is unavailable, so equipment 1 cannot be checked. "
              "The loan was not created; try again later.")
LID = Path(description="Loan id", examples=[1])


@asynccontextmanager
async def lifespan(app: FastAPI):
    store.init()
    app.state.publisher = events.start_publisher(store)
    yield
    if app.state.publisher:
        app.state.publisher.stop()
    tracing.flush()                               # send the last spans to Jaeger


app = FastAPI(
    title="Equipment Lending - Loan service",
    version="3.0.0",
    description=(
        "Create, change and cancel loans. Overlapping active loans for the same item are rejected (409).\n\n"
        "* Reached through the gateway under `/api` (e.g. `GET /api/loans`).\n"
        "* Dates are ISO `YYYY-MM-DD`; loan ranges are inclusive (a loan ending on the 15th blocks the 15th).\n"
        "* Errors return JSON `{\"detail\": \"...\"}`: **404** unknown id, **409** business-rule conflict, "
        "**422** invalid input, **503** the equipment-service could not be asked (nothing was changed)."),
    lifespan=lifespan,
    docs_url="/api/docs/loans",
    redoc_url=None,
    openapi_url="/api/openapi/loans.json",
    servers=[{"url": "/api", "description": "Gateway"}],
    openapi_tags=[{"name": "loans", "description": "Loans of an item for a date range"}],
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
    publisher = getattr(app.state, "publisher", None)
    # standby: another worker process of this service sends the events (events.py)
    broker = ("disabled" if publisher is None else "connected" if publisher.connected
              else "standby" if publisher.standby else "reconnecting")
    return {"status": "ok", "service": SERVICE, "broker": broker, "outbox_pending": events.pending(store)}


def _loan_or_404(conn, lid: int) -> dict:
    row = conn.execute("SELECT * FROM loan WHERE id = ?", (lid,)).fetchone()
    if not row:
        raise HTTPException(404, f"Loan {lid} not found")
    return dict(row)


def _check_no_overlap(conn, equipment_id: int, d_from: date, d_to: date, ignore_loan: int | None = None):
    """Business rule: an item cannot be on two active loans whose (inclusive) date ranges intersect."""
    clash = conn.execute(
        """SELECT id FROM loan
           WHERE equipment_id = ? AND status = 'active' AND id IS NOT ?
             AND date_from <= ? AND ? <= date_to""",
        (equipment_id, ignore_loan, d_to.isoformat(), d_from.isoformat()),
    ).fetchone()
    if clash:
        raise HTTPException(409, f"Equipment {equipment_id} is already loaned in that period (loan {clash['id']})")


def _event(conn, kind: str, loan: dict, request: Request) -> None:
    body = {k: loan[k] for k in ("id", "equipment_id", "borrower", "date_from", "date_to", "status", "version")}
    body["request_id"] = request.headers.get("X-Request-ID")      # traces the event back to the request
    events.publish(conn, f"loan.{kind}", body)


@app.get("/loans", response_model=list[Loan], tags=["loans"], summary="List loans")
def list_loans(include_cancelled: bool = Query(False, description="Also return cancelled loans")):
    # The most frequent request, and its answer grows with the number of loans. SQLite builds the
    # whole JSON list and returns it as one value: Python's sqlite3 lets go of the interpreter lock
    # (GIL) and takes it back for every row it reads, and with dozens of request threads waiting for
    # that lock a list of a thousand loans took seconds under load (checkpoint 8,
    # documentation/performance.md). The JSON has exactly the fields of the Loan model.
    where = "" if include_cancelled else "WHERE status = 'active'"
    with store.connect() as conn:
        body = conn.execute(f"SELECT json_group_array({LOAN_JSON} ORDER BY id) FROM loan {where}").fetchone()[0]
    return Response(body, media_type="application/json")


@app.get("/loans/{lid}", response_model=Loan, tags=["loans"], summary="Get one loan", responses={**E404_LOAN})
def get_loan(lid: int = LID):
    with store.connect() as conn:
        return _loan_or_404(conn, lid)


@app.post("/loans", response_model=Loan, status_code=201, tags=["loans"], summary="Create a loan",
          description="Asks the equipment-service directly whether the item exists, then checks the "
                      "no-overlap rule and saves the loan together with its `loan.created` event.",
          responses={**E404_EQ, **E409_OVERLAP, **E422, **E503_EQ})
def create_loan(body: LoanIn, request: Request):
    # direct call outside the database transaction: no lock is held while waiting for the network
    try:
        exists = equipment_client.equipment_exists(body.equipment_id, request.headers.get("X-Request-ID"))
    except equipment_client.Unavailable:
        raise HTTPException(503, f"The equipment service is unavailable, so equipment {body.equipment_id} "
                                 "cannot be checked. The loan was not created; try again later.")
    if not exists:
        raise HTTPException(404, f"Equipment {body.equipment_id} not found")
    with store.transaction() as conn:
        # the item may have been released for removal since the check above (same transaction lock
        # as release_equipment, so one of the two always sees the other)
        if conn.execute("SELECT 1 FROM removed_equipment WHERE equipment_id = ?", (body.equipment_id,)).fetchone():
            raise HTTPException(404, f"Equipment {body.equipment_id} not found")
        _check_no_overlap(conn, body.equipment_id, body.date_from, body.date_to)
        cur = conn.execute(
            "INSERT INTO loan (equipment_id, borrower, date_from, date_to) VALUES (?, ?, ?, ?)",
            (body.equipment_id, body.borrower, body.date_from.isoformat(), body.date_to.isoformat()))
        loan = _loan_or_404(conn, cur.lastrowid)
        trace.get_current_span().set_attribute("loan.id", loan["id"])
        _event(conn, "created", loan, request)
    return loan


@app.patch("/loans/{lid}", response_model=Loan, tags=["loans"], summary="Change a loan",
           responses={**E404_LOAN, **err(409, "New dates overlap another active loan, or the loan is cancelled",
                                         "Loan 2 is cancelled"), **E422})
def change_loan(body: LoanPatch, request: Request, lid: int = LID):
    with store.transaction() as conn:
        cur = _loan_or_404(conn, lid)
        if cur["status"] != "active":
            raise HTTPException(409, f"Loan {lid} is cancelled")
        upd = body.model_dump(exclude_none=True)
        d_from = upd.get("date_from", date.fromisoformat(cur["date_from"]))
        d_to = upd.get("date_to", date.fromisoformat(cur["date_to"]))
        if d_to < d_from:
            raise HTTPException(422, "date_to must be on or after date_from")
        _check_no_overlap(conn, cur["equipment_id"], d_from, d_to, ignore_loan=lid)
        conn.execute("UPDATE loan SET borrower = ?, date_from = ?, date_to = ?, version = version + 1 WHERE id = ?",
                     (upd.get("borrower", cur["borrower"]), d_from.isoformat(), d_to.isoformat(), lid))
        loan = _loan_or_404(conn, lid)
        _event(conn, "changed", loan, request)
    return loan


@app.post("/loans/{lid}/cancel", response_model=Loan, tags=["loans"], summary="Cancel a loan",
          description="Marks the loan as cancelled (kept as history) and frees its dates.",
          responses={**E404_LOAN})
def cancel_loan(request: Request, lid: int = LID):
    with store.transaction() as conn:
        if _loan_or_404(conn, lid)["status"] == "active":
            conn.execute("UPDATE loan SET status = 'cancelled', version = version + 1 WHERE id = ?", (lid,))
            _event(conn, "cancelled", _loan_or_404(conn, lid), request)
        return _loan_or_404(conn, lid)


# ---------- internal API: called directly by the equipment-service, not routed by the gateway ----------
@app.delete("/internal/equipment/{eid}/loans", include_in_schema=False)
def release_equipment(eid: int, request: Request):
    """Before an item is removed: refuse (409) if it has active or upcoming loans, otherwise remember
    the item as removed (no new loans for it), remove its loan history and publish loan.deleted for
    each loan. Idempotent (a repeat removes nothing)."""
    with store.transaction() as conn:
        active = conn.execute(
            "SELECT COUNT(*) FROM loan WHERE equipment_id = ? AND status = 'active' AND date_to >= ?",
            (eid, date.today().isoformat())).fetchone()[0]
        if active:
            raise HTTPException(409, f"Equipment {eid} has {active} active/upcoming loan(s); cancel them first")
        conn.execute("INSERT OR IGNORE INTO removed_equipment (equipment_id) VALUES (?)", (eid,))
        loans = [dict(r) for r in conn.execute("SELECT * FROM loan WHERE equipment_id = ?", (eid,))]
        for loan in loans:
            conn.execute("DELETE FROM loan WHERE id = ?", (loan["id"],))
            _event(conn, "deleted", {**loan, "status": "deleted", "version": loan["version"] + 1}, request)
    return {"equipment_id": eid, "deleted_loans": len(loans)}
