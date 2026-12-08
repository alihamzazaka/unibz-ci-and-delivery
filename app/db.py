"""SQLite persistence: every service owns its own database file.

equipment-service -> /data/equipment.db, loan-service -> /data/loans.db, each on its own
Docker volume. A service never opens the other one's file; data it needs from the other
service arrives as events (see messaging.py) and is stored in a local *_copy table.

LENDING_DATA_DIR changes the directory (default: ./data next to the code).
"""
import os
import sqlite3
import threading
from contextlib import contextmanager

DATA_DIR = os.getenv("LENDING_DATA_DIR", os.path.join(os.path.dirname(__file__), "..", "data"))

# Transactional outbox: an event is written in the same transaction as the change it
# describes, then sent to the message broker by a background worker. If the broker is
# down, events wait here instead of being lost.
OUTBOX_SCHEMA = """
CREATE TABLE IF NOT EXISTS outbox (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    routing_key  TEXT NOT NULL,
    body         TEXT NOT NULL,
    created_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    published_at TEXT
);
"""


class Database:
    def __init__(self, filename: str, schema: str):
        self.path = os.path.join(DATA_DIR, filename)
        self.schema = schema + OUTBOX_SCHEMA
        self.committed = threading.Event()   # wakes the outbox worker after a write

    def init(self) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        with self.connect() as conn:
            conn.executescript(self.schema)

    @contextmanager
    def connect(self):
        # isolation_level=None: autocommit unless a transaction is opened explicitly.
        # timeout: the API and the message worker are separate threads writing the same file.
        conn = sqlite3.connect(self.path, isolation_level=None, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def transaction(self):
        """BEGIN IMMEDIATE ... COMMIT: checks, the change and its outbox event are atomic."""
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        self.committed.set()
