"""SQLite persistence. The DB file survives restarts (set LENDING_DB to change location)."""
import os
import sqlite3
from contextlib import contextmanager

DB_PATH = os.getenv("LENDING_DB", os.path.join(os.path.dirname(__file__), "..", "data", "lending.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS equipment (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS loan (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    equipment_id INTEGER NOT NULL REFERENCES equipment(id),
    borrower     TEXT NOT NULL DEFAULT '',
    date_from    TEXT NOT NULL,
    date_to      TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'cancelled'))
);
"""


def init_db() -> None:
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    with connect() as conn:
        conn.executescript(SCHEMA)


@contextmanager
def connect():
    # isolation_level=None + explicit BEGIN IMMEDIATE in writers -> overlap check and insert are atomic
    conn = sqlite3.connect(DB_PATH, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
    finally:
        conn.close()
