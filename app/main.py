"""Equipment lending REST API. Interactive docs: /docs (Swagger UI), /redoc."""
from contextlib import asynccontextmanager
from datetime import date
from typing import Optional

import os

from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator

from . import db


# ---------- models ----------
class EquipmentIn(BaseModel):
    name: str = Field(min_length=1, examples=["Canon EOS R6"])
    description: str = Field("", examples=["Mirrorless camera with 24-105mm lens"])


class EquipmentPatch(BaseModel):
    name: Optional[str] = Field(None, min_length=1)
    description: Optional[str] = None


class Equipment(EquipmentIn):
    id: int


class LoanIn(BaseModel):
    equipment_id: int
    borrower: str = Field("", examples=["alice"])
    date_from: date
    date_to: date

    @model_validator(mode="after")
    def check_range(self):
        if self.date_to < self.date_from:
            raise ValueError("date_to must be on or after date_from")
        return self


class LoanPatch(BaseModel):
    borrower: Optional[str] = None
    date_from: Optional[date] = None
    date_to: Optional[date] = None


class Loan(LoanIn):
    id: int
    status: str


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
    description="Manage equipment and loans. Overlapping loans for the same item are rejected (409).",
    lifespan=lifespan,
)


STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
app.mount("/ui", StaticFiles(directory=STATIC_DIR, html=True), name="ui")


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/ui/")


@app.get("/health", tags=["meta"])
def health():
    return {"status": "ok"}


# ----- equipment -----
@app.get("/equipment", response_model=list[Equipment], tags=["equipment"])
def list_equipment():
    with db.connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM equipment ORDER BY id")]


@app.get("/equipment/search", response_model=list[Equipment], tags=["equipment"],
         summary="Equipment available for the whole date range")
def search_equipment(date_from: date = Query(..., alias="from"), date_to: date = Query(..., alias="to")):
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


@app.get("/equipment/{eid}", response_model=Equipment, tags=["equipment"])
def get_equipment(eid: int):
    with db.connect() as conn:
        return dict(_equipment_or_404(conn, eid))


@app.post("/equipment", response_model=Equipment, status_code=201, tags=["equipment"])
def add_equipment(body: EquipmentIn):
    with db.connect() as conn:
        cur = conn.execute("INSERT INTO equipment (name, description) VALUES (?, ?)", (body.name, body.description))
        return dict(_equipment_or_404(conn, cur.lastrowid))


@app.patch("/equipment/{eid}", response_model=Equipment, tags=["equipment"])
def update_equipment(eid: int, body: EquipmentPatch):
    with db.connect() as conn:
        cur = dict(_equipment_or_404(conn, eid))
        cur.update(body.model_dump(exclude_none=True))
        conn.execute("UPDATE equipment SET name = ?, description = ? WHERE id = ?",
                     (cur["name"], cur["description"], eid))
        return cur


@app.delete("/equipment/{eid}", status_code=204, tags=["equipment"])
def remove_equipment(eid: int):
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
@app.get("/loans", response_model=list[Loan], tags=["loans"])
def list_loans(include_cancelled: bool = False):
    sql = "SELECT * FROM loan" + ("" if include_cancelled else " WHERE status = 'active'") + " ORDER BY id"
    with db.connect() as conn:
        return [_loan(r) for r in conn.execute(sql)]


@app.get("/loans/{lid}", response_model=Loan, tags=["loans"])
def get_loan(lid: int):
    with db.connect() as conn:
        return _loan(_loan_or_404(conn, lid))


@app.post("/loans", response_model=Loan, status_code=201, tags=["loans"],
          responses={409: {"description": "Overlaps an existing loan"}})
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


@app.patch("/loans/{lid}", response_model=Loan, tags=["loans"],
           responses={409: {"description": "New dates overlap an existing loan"}})
def change_loan(lid: int, body: LoanPatch):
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


@app.post("/loans/{lid}/cancel", response_model=Loan, tags=["loans"])
def cancel_loan(lid: int):
    with db.connect() as conn:
        _loan_or_404(conn, lid)
        conn.execute("UPDATE loan SET status = 'cancelled' WHERE id = ?", (lid,))
        return _loan(_loan_or_404(conn, lid))
