"""The equipment-service's own SQLite database (equipment.db). No other service opens this file.

Tables:
  equipment     - owned by this service
  booking_copy  - read-only copy of the loan-service's booked dates, kept up to date by
                  loan.* events from RabbitMQ (see loan_events.py); used by the search
"""
import os
import sqlite3
import threading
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


@contextmanager
def one_process_at_a_time(lock_path: str):
    """Several worker processes (WEB_CONCURRENCY) start at the same moment; this lets one at a time
    set up the database file (changing the journal mode needs the file to itself, so the others
    would get "database is locked"). Without fcntl (Windows, the unit tests) there is one process."""
    try:
        import fcntl
    except ImportError:
        yield
        return
    with open(lock_path, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


class Database:
    def __init__(self, path: str):
        self.path = path
        self.writer = threading.Lock()

    def init(self) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        with one_process_at_a_time(self.path + ".init-lock"), self.connect() as conn:
            conn.execute(f"PRAGMA journal_mode={JOURNAL_MODE}")
            conn.executescript(SCHEMA)
            for table in OBSOLETE:
                conn.execute(f"DROP TABLE IF EXISTS {table}")

    @contextmanager
    def connect(self):
        # autocommit unless a transaction is opened; timeout: the API and the event consumer write in parallel
        conn = sqlite3.connect(self.path, isolation_level=None, timeout=10)
        conn.row_factory = sqlite3.Row
        # with the write-ahead log, NORMAL does not wait for the disk at every commit (only at
        # checkpoints): a crash of the computer can lose the last commits, never corrupt the file
        conn.execute("PRAGMA synchronous=NORMAL")
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def transaction(self):
        # One writer at a time per process: SQLite has a single write lock, and threads that find it
        # taken sleep and poll (up to 100 ms per try), so with dozens of request threads the lock
        # stood unused between them and the writes queued for seconds under load. Here they wait on
        # a Python lock that wakes the next one at once (checkpoint 8, documentation/performance.md).
        # (Across the worker processes SQLite's own lock is used: a file lock taken before opening
        # the transaction was tried and was slower, see documentation/performance.md.)
        with self.writer, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise


store = Database(os.path.join(DATA_DIR, "equipment.db"))
