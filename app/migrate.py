"""One-off upgrade: split the old shared database (lending.db) into the per-service databases.

    python -m app.migrate equipment /legacy/lending.db   -> equipment.db (equipment + booking_copy)
    python -m app.migrate loans     /legacy/lending.db   -> loans.db     (loan + equipment_copy)

Each service gets the rows it owns plus its copy of the other service's data, so the
copies are complete without replaying events. Does nothing if the target already has data.
"""
import os
import sqlite3
import sys

from . import equipment_service, loan_service

PLAN = {
    "equipment": (equipment_service.store, "equipment", [
        "INSERT INTO equipment (id, name, description) SELECT id, name, description FROM old.equipment",
        """INSERT INTO booking_copy (loan_id, equipment_id, date_from, date_to, status, version)
           SELECT id, equipment_id, date_from, date_to, status, 1 FROM old.loan""",
    ]),
    "loans": (loan_service.store, "loan", [
        """INSERT INTO loan (id, equipment_id, borrower, date_from, date_to, status)
           SELECT id, equipment_id, borrower, date_from, date_to, status FROM old.loan""",
        "INSERT INTO equipment_copy (id, name, version) SELECT id, name, 1 FROM old.equipment",
    ]),
}


def migrate(service: str, legacy_path: str) -> str:
    store, owned, statements = PLAN[service]
    if not os.path.isfile(legacy_path):
        raise FileNotFoundError(legacy_path)
    store.init()
    with store.connect() as conn:
        conn.execute("ATTACH DATABASE ? AS old", (legacy_path,))   # not allowed inside a transaction
        conn.execute("BEGIN IMMEDIATE")
        try:
            if conn.execute(f"SELECT COUNT(*) FROM {owned}").fetchone()[0]:
                conn.execute("ROLLBACK")
                return f"{store.path} already has data; nothing to do"
            for sql in statements:
                conn.execute(sql)
            # new ids continue after the old ones, also after deleted rows (AUTOINCREMENT never reuses an id)
            conn.execute("""UPDATE sqlite_sequence SET seq = MAX(seq, COALESCE(
                              (SELECT seq FROM old.sqlite_sequence WHERE name = ?), 0)) WHERE name = ?""",
                         (owned, owned))
            count = conn.execute(f"SELECT COUNT(*) FROM {owned}").fetchone()[0]
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    return f"{store.path}: imported {count} {owned} row(s) from {legacy_path}"


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in PLAN:
        sys.exit(__doc__)
    try:
        print(migrate(sys.argv[1], sys.argv[2]))
    except (sqlite3.Error, FileNotFoundError) as exc:
        sys.exit(f"migration failed: {exc}")
