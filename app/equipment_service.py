"""Equipment service: the catalogue of items that can be lent.

Container: equipment-service. Gateway routes /api/equipment/* here.
Shared-database stage: availability search and the "no removal while loaned"
rule still read the loan table directly from the shared database.
"""
from datetime import date
from typing import Optional

from fastapi import HTTPException, Path, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from . import db
from .common import E422, create_app, err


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


E404_EQ = err(404, "No equipment with this id", "Equipment 7 not found")
EID = Path(description="Equipment id", examples=[1])

app = create_app(
    name="equipment-service",
    slug="equipment",
    title="Equipment Lending - Equipment service",
    description="Manage the equipment that can be lent and search what is available in a date range.",
    tags=[{"name": "equipment", "description": "Items that can be lent"}],
)


def _equipment_or_404(conn, eid: int):
    row = conn.execute("SELECT * FROM equipment WHERE id = ?", (eid,)).fetchone()
    if not row:
        raise HTTPException(404, f"Equipment {eid} not found")
    return row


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
            responses={**E404_EQ, **err(409, "The item has active or upcoming loans",
                                        "Equipment 1 has 1 active/upcoming loan(s); cancel them first")})
def remove_equipment(eid: int = EID):
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            _equipment_or_404(conn, eid)
            active = conn.execute(
                "SELECT COUNT(*) FROM loan WHERE equipment_id = ? AND status = 'active' AND date_to >= ?",
                (eid, date.today().isoformat())).fetchone()[0]
            if active:
                raise HTTPException(409, f"Equipment {eid} has {active} active/upcoming loan(s); cancel them first")
            conn.execute("DELETE FROM loan WHERE equipment_id = ?", (eid,))
            conn.execute("DELETE FROM equipment WHERE id = ?", (eid,))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return Response(status_code=204)
