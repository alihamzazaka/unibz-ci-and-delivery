"""Equipment lending REST API. Interactive docs: /docs (Swagger UI), /redoc."""
from contextlib import asynccontextmanager
from datetime import date
from typing import Optional

import os

from fastapi import FastAPI, HTTPException, Path, Query, Response
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import db


# ---------- models ----------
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


class Error(BaseModel):
    """Body of every 404/409 error (and of 422 errors raised by business checks)."""
    detail: str


def _err(code: int, description: str, example: str) -> dict:
    return {code: {"model": Error, "description": description,
                   "content": {"application/json": {"example": {"detail": example}}}}}


E404_EQ = _err(404, "No equipment with this id", "Equipment 7 not found")
E404_LOAN = _err(404, "No loan with this id", "Loan 7 not found")
E409_OVERLAP = _err(409, "Overlaps another active loan of the same equipment",
                    "Equipment 1 is already loaned in that period (loan 3)")
E422 = {422: {"description": "Invalid input: missing/ill-typed field, bad date, or end date before start date"}}
EID = Path(description="Equipment id", examples=[1])
LID = Path(description="Loan id", examples=[1])


# ---------- helpers ----------
def _equipment_or_404(conn, eid: int):
    row = conn.execute("SELECT * FROM equipment WHERE id = ?", (eid,)).fetchone()
    if not row:
        raise HTTPException(404, f"Equipment {eid} not found")
    return row


def _loan_or_404(conn, lid: int):
    row = conn.execute("SELECT * FROM loan WHERE id = ?", (lid,)).fetchone()
    if not row:
        raise HTTPException(404, f"Loan {lid} not found")
    return row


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


def _loan(row) -> Loan:
    return Loan(**dict(row))


# ---------- app ----------
@asynccontextmanager
async def lifespan(_app):
    db.init_db()
    yield


app = FastAPI(
    title="Equipment Lending API",
    version="1.0.0",
    description=(
        "Manage equipment and loans.\n\n"
        "* Dates are ISO `YYYY-MM-DD`; loan ranges are inclusive (a loan ending on the 15th blocks the 15th).\n"
        "* Overlapping active loans for the same item are rejected with **409 Conflict**.\n"
        "* Errors return JSON `{\"detail\": \"...\"}`: **404** unknown id, **409** business-rule conflict, "
        "**422** invalid input."),
    openapi_tags=[
        {"name": "equipment", "description": "Items that can be lent"},
        {"name": "loans", "description": "Loans of an item for a date range"},
        {"name": "meta", "description": "Service status"},
    ],
    lifespan=lifespan,
)


STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
app.mount("/ui", StaticFiles(directory=STATIC_DIR, html=True), name="ui")


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/ui/")


@app.get("/health", tags=["meta"], summary="Health check")
def health():
    return {"status": "ok"}


# ----- equipment -----
@app.get("/equipment", response_model=list[Equipment], tags=["equipment"], summary="List equipment")
def list_equipment():
    with db.connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM equipment ORDER BY id")]


@app.get("/equipment/search", response_model=list[Equipment], tags=["equipment"],
         summary="Equipment available for the whole date range", responses={**E422})
def search_equipment(
    date_from: date = Query(..., alias="from", description="Start of the range (inclusive)", examples=["2027-01-12"]),
    date_to: date = Query(..., alias="to", description="End of the range (inclusive)", examples=["2027-01-13"]),
):
    if date_to < date_from:
        raise HTTPException(422, "'to' must be on or after 'from'")
    with db.connect() as conn:
        rows = conn.execute(
            """SELECT * FROM equipment e WHERE NOT EXISTS (
                 SELECT 1 FROM loan l WHERE l.equipment_id = e.id AND l.status = 'active'
                   AND l.date_from <= ? AND ? <= l.date_to)
               ORDER BY e.id""",
            (date_to.isoformat(), date_from.isoformat()),
        )
        return [dict(r) for r in rows]


@app.get("/equipment/{eid}", response_model=Equipment, tags=["equipment"], summary="Get one item",
         responses={**E404_EQ})
def get_equipment(eid: int = EID):
    with db.connect() as conn:
        return dict(_equipment_or_404(conn, eid))


@app.post("/equipment", response_model=Equipment, status_code=201, tags=["equipment"], summary="Add equipment",
          responses={**E422})
def add_equipment(body: EquipmentIn):
    with db.connect() as conn:
        cur = conn.execute("INSERT INTO equipment (name, description) VALUES (?, ?)", (body.name, body.description))
        return dict(_equipment_or_404(conn, cur.lastrowid))


@app.patch("/equipment/{eid}", response_model=Equipment, tags=["equipment"], summary="Update equipment",
           responses={**E404_EQ, **E422})
def update_equipment(body: EquipmentPatch, eid: int = EID):
    with db.connect() as conn:
        cur = dict(_equipment_or_404(conn, eid))
        cur.update(body.model_dump(exclude_none=True))
        conn.execute("UPDATE equipment SET name = ?, description = ? WHERE id = ?",
                     (cur["name"], cur["description"], eid))
        return cur


@app.delete("/equipment/{eid}", status_code=204, tags=["equipment"], summary="Remove equipment",
            responses={**E404_EQ, **_err(409, "The item has active or upcoming loans",
                                         "Equipment 1 has 1 active/upcoming loan(s); cancel them first")})
def remove_equipment(eid: int = EID):
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _equipment_or_404(conn, eid)
        active = conn.execute(
            "SELECT COUNT(*) FROM loan WHERE equipment_id = ? AND status = 'active' AND date_to >= ?",
            (eid, date.today().isoformat())).fetchone()[0]
        if active:
            conn.execute("ROLLBACK")
            raise HTTPException(409, f"Equipment {eid} has {active} active/upcoming loan(s); cancel them first")
        conn.execute("DELETE FROM loan WHERE equipment_id = ?", (eid,))
        conn.execute("DELETE FROM equipment WHERE id = ?", (eid,))
        conn.execute("COMMIT")
    return Response(status_code=204)


# ----- loans -----
@app.get("/loans", response_model=list[Loan], tags=["loans"], summary="List loans")
def list_loans(include_cancelled: bool = Query(False, description="Also return cancelled loans")):
    sql = "SELECT * FROM loan" + ("" if include_cancelled else " WHERE status = 'active'") + " ORDER BY id"
    with db.connect() as conn:
        return [_loan(r) for r in conn.execute(sql)]


@app.get("/loans/{lid}", response_model=Loan, tags=["loans"], summary="Get one loan", responses={**E404_LOAN})
def get_loan(lid: int = LID):
    with db.connect() as conn:
        return _loan(_loan_or_404(conn, lid))


@app.post("/loans", response_model=Loan, status_code=201, tags=["loans"], summary="Create a loan",
          responses={**E404_EQ, **E409_OVERLAP, **E422})
def create_loan(body: LoanIn):
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            _equipment_or_404(conn, body.equipment_id)
            _check_no_overlap(conn, body.equipment_id, body.date_from, body.date_to)
            cur = conn.execute(
                "INSERT INTO loan (equipment_id, borrower, date_from, date_to) VALUES (?, ?, ?, ?)",
                (body.equipment_id, body.borrower, body.date_from.isoformat(), body.date_to.isoformat()))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        return _loan(_loan_or_404(conn, cur.lastrowid))


@app.patch("/loans/{lid}", response_model=Loan, tags=["loans"], summary="Change a loan",
           responses={**E404_LOAN, **_err(409, "New dates overlap another active loan, or the loan is cancelled",
                                          "Loan 2 is cancelled"), **E422})
def change_loan(body: LoanPatch, lid: int = LID):
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            cur = dict(_loan_or_404(conn, lid))
            if cur["status"] != "active":
                raise HTTPException(409, f"Loan {lid} is cancelled")
            upd = body.model_dump(exclude_none=True)
            d_from = upd.get("date_from", date.fromisoformat(cur["date_from"]))
            d_to = upd.get("date_to", date.fromisoformat(cur["date_to"]))
            if d_to < d_from:
                raise HTTPException(422, "date_to must be on or after date_from")
            _check_no_overlap(conn, cur["equipment_id"], d_from, d_to, ignore_loan=lid)
            conn.execute("UPDATE loan SET borrower = ?, date_from = ?, date_to = ? WHERE id = ?",
                         (upd.get("borrower", cur["borrower"]), d_from.isoformat(), d_to.isoformat(), lid))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        return _loan(_loan_or_404(conn, lid))


@app.post("/loans/{lid}/cancel", response_model=Loan, tags=["loans"], summary="Cancel a loan",
          description="Marks the loan as cancelled (kept as history) and frees its dates.",
          responses={**E404_LOAN})
def cancel_loan(lid: int = LID):
    with db.connect() as conn:
        _loan_or_404(conn, lid)
        conn.execute("UPDATE loan SET status = 'cancelled' WHERE id = ?", (lid,))
        return _loan(_loan_or_404(conn, lid))
