"""The equipment-service's own SQLite database (equipment.db). No other service opens this file.

Tables:
  equipment     - owned by this service
  booking_copy  - read-only copy of the loan-service's booked dates, kept up to date by
                  loan.* events from RabbitMQ (see loan_events.py); used by the search
"""
import os
import sqlite3
from contextlib import contextmanager

DATA_DIR = os.getenv("LENDING_DATA_DIR", os.path.join(os.path.dirname(__file__), "..", "data"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS equipment (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT ''
);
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


# Tables of earlier versions that this service no longer owns or uses; removed when it starts, so an
# upgraded database holds only this service's data.
# outbox: checkpoint 5's equipment events, no longer published (equipment changes are rare and
# the loan-service asks directly). equipment_copy: never belonged here.
OBSOLETE = ('outbox', 'equipment_copy')

# Write-ahead log (checkpoint 8): readers do not wait for a writer and a writer does not wait for
# readers, so reads stay fast while another request or the event thread commits. With the default
# rollback journal every commit locked out all readers: under load the requests queued for the lock
# (documentation/performance.md). The setting is stored in the database file.
JOURNAL_MODE = "wal"


class Database:
    def __init__(self, path: str):
        self.path = path

    def init(self) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        with self.connect() as conn:
            conn.execute(f"PRAGMA journal_mode={JOURNAL_MODE}")
            conn.executescript(SCHEMA)
            for table in OBSOLETE:
                conn.execute(f"DROP TABLE IF EXISTS {table}")

    @contextmanager
    def connect(self):
        # autocommit unless a transaction is opened; timeout: the API and the event consumer write in parallel
        conn = sqlite3.connect(self.path, isolation_level=None, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def transaction(self):
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise


store = Database(os.path.join(DATA_DIR, "equipment.db"))
