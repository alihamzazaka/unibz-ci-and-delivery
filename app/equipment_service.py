"""Equipment service: the catalogue of items that can be lent.

Container: equipment-service. Gateway routes /api/equipment/* here.
Own database: equipment.db. Publishes equipment.created/updated/deleted.
Needs the loans for the availability search and the "no removal while loaned" rule:
it keeps them in booking_copy, filled from the loan-service's loan.* events.
"""
from datetime import date
from typing import Optional

from fastapi import HTTPException, Path, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from . import db
from .common import E422, create_app, err
from .messaging import publish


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


SCHEMA = """
CREATE TABLE IF NOT EXISTS equipment (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    version     INTEGER NOT NULL DEFAULT 1
);
-- copy of the loan-service's loans (only what this service needs), updated by loan.* events
CREATE TABLE IF NOT EXISTS booking_copy (
    loan_id      INTEGER PRIMARY KEY,
    equipment_id INTEGER NOT NULL,
    date_from    TEXT NOT NULL,
    date_to      TEXT NOT NULL,
    status       TEXT NOT NULL,           -- active, cancelled or deleted
    version      INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS booking_copy_equipment ON booking_copy (equipment_id, status);
"""
store = db.Database("equipment.db", SCHEMA)
SUBSCRIBES = ["loan.*"]


def handle_event(routing_key: str, loan: dict) -> None:
    """Keep booking_copy up to date. Idempotent: an event older than (or equal to) what we have is ignored."""
    with store.transaction() as conn:
        conn.execute(
            """INSERT INTO booking_copy (loan_id, equipment_id, date_from, date_to, status, version)
               VALUES (:id, :equipment_id, :date_from, :date_to, :status, :version)
               ON CONFLICT (loan_id) DO UPDATE SET equipment_id = excluded.equipment_id,
                 date_from = excluded.date_from, date_to = excluded.date_to,
                 status = excluded.status, version = excluded.version
               WHERE excluded.version > booking_copy.version""", loan)


def _event(conn, kind: str, row, deleted: bool = False) -> None:
    item = {k: row[k] for k in ("id", "name", "description", "version")}
    publish(conn, f"equipment.{kind}", {**item, "deleted": deleted})


E404_EQ = err(404, "No equipment with this id", "Equipment 7 not found")
EID = Path(description="Equipment id", examples=[1])

app = create_app(
    name="equipment-service",
    slug="equipment",
    title="Equipment Lending - Equipment service",
    description="Manage the equipment that can be lent and search what is available in a date range.",
    tags=[{"name": "equipment", "description": "Items that can be lent"}],
    database=store,
    subscribes=SUBSCRIBES,
    handle=handle_event,
)

COLUMNS = "id, name, description"


def _equipment_or_404(conn, eid: int):
    row = conn.execute("SELECT * FROM equipment WHERE id = ?", (eid,)).fetchone()
    if not row:
        raise HTTPException(404, f"Equipment {eid} not found")
    return row


@app.get("/equipment", response_model=list[Equipment], tags=["equipment"], summary="List equipment")
def list_equipment():
    with store.connect() as conn:
        return [dict(r) for r in conn.execute(f"SELECT {COLUMNS} FROM equipment ORDER BY id")]


@app.get("/equipment/search", response_model=list[Equipment], tags=["equipment"],
         summary="Equipment available for the whole date range", responses={**E422})
def search_equipment(
    date_from: date = Query(..., alias="from", description="Start of the range (inclusive)", examples=["2027-01-12"]),
    date_to: date = Query(..., alias="to", description="End of the range (inclusive)", examples=["2027-01-13"]),
):
    if date_to < date_from:
        raise HTTPException(422, "'to' must be on or after 'from'")
    with store.connect() as conn:
        rows = conn.execute(
            f"""SELECT {COLUMNS} FROM equipment e WHERE NOT EXISTS (
                 SELECT 1 FROM booking_copy b WHERE b.equipment_id = e.id AND b.status = 'active'
                   AND b.date_from <= ? AND ? <= b.date_to)
               ORDER BY e.id""",
            (date_to.isoformat(), date_from.isoformat()),
        )
        return [dict(r) for r in rows]


@app.get("/equipment/{eid}", response_model=Equipment, tags=["equipment"], summary="Get one item",
         responses={**E404_EQ})
def get_equipment(eid: int = EID):
    with store.connect() as conn:
        return dict(_equipment_or_404(conn, eid))


@app.post("/equipment", response_model=Equipment, status_code=201, tags=["equipment"], summary="Add equipment",
          responses={**E422})
def add_equipment(body: EquipmentIn):
    with store.transaction() as conn:
        cur = conn.execute("INSERT INTO equipment (name, description) VALUES (?, ?)", (body.name, body.description))
        row = _equipment_or_404(conn, cur.lastrowid)
        _event(conn, "created", row)
    return dict(row)


@app.patch("/equipment/{eid}", response_model=Equipment, tags=["equipment"], summary="Update equipment",
           responses={**E404_EQ, **E422})
def update_equipment(body: EquipmentPatch, eid: int = EID):
    with store.transaction() as conn:
        cur = dict(_equipment_or_404(conn, eid))
        cur.update(body.model_dump(exclude_none=True))
        conn.execute("UPDATE equipment SET name = ?, description = ?, version = version + 1 WHERE id = ?",
                     (cur["name"], cur["description"], eid))
        row = _equipment_or_404(conn, eid)
        _event(conn, "updated", row)
    return dict(row)


@app.delete("/equipment/{eid}", status_code=204, tags=["equipment"], summary="Remove equipment",
            responses={**E404_EQ, **err(409, "The item has active or upcoming loans",
                                        "Equipment 1 has 1 active/upcoming loan(s); cancel them first")})
def remove_equipment(eid: int = EID):
    with store.transaction() as conn:
        row = dict(_equipment_or_404(conn, eid))
        active = conn.execute(
            "SELECT COUNT(*) FROM booking_copy WHERE equipment_id = ? AND status = 'active' AND date_to >= ?",
            (eid, date.today().isoformat())).fetchone()[0]
        if active:
            raise HTTPException(409, f"Equipment {eid} has {active} active/upcoming loan(s); cancel them first")
        conn.execute("DELETE FROM equipment WHERE id = ?", (eid,))
        # the loan-service removes the item's loan history when it receives this event
        _event(conn, "deleted", {**row, "version": row["version"] + 1}, deleted=True)
    return Response(status_code=204)
