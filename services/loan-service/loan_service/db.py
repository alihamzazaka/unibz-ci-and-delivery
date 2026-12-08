"""The loan-service's own SQLite database (loans.db). No other service opens this file.

Tables:
  loan    - owned by this service
  outbox  - loan.* events waiting to be sent to RabbitMQ (see events.py)
"""
import os
import sqlite3
import threading
from contextlib import contextmanager

DATA_DIR = os.getenv("LENDING_DATA_DIR", os.path.join(os.path.dirname(__file__), "..", "data"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS loan (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    equipment_id INTEGER NOT NULL,          -- id in the equipment-service (no foreign key across services)
    borrower     TEXT NOT NULL DEFAULT '',
    date_from    TEXT NOT NULL,
    date_to      TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'cancelled')),
    version      INTEGER NOT NULL DEFAULT 1 -- grows with every change; carried by every event
);
-- Transactional outbox: an event is written in the same transaction as the change it
-- describes, then sent by the publisher thread. If RabbitMQ is down, events wait here.
CREATE TABLE IF NOT EXISTS outbox (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    routing_key  TEXT NOT NULL,
    body         TEXT NOT NULL,
    created_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    published_at TEXT
);
"""


class Database:
    def __init__(self, path: str):
        self.path = path
        self.committed = threading.Event()   # wakes the publisher after a write

    def init(self) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        with self.connect() as conn:
            conn.executescript(SCHEMA)

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.path, isolation_level=None, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def transaction(self):
        """BEGIN IMMEDIATE ... COMMIT: the overlap check, the change and its event are atomic."""
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        self.committed.set()


store = Database(os.path.join(DATA_DIR, "loans.db"))
