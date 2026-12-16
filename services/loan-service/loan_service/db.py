"""The loan-service's own SQLite database (loans.db). No other service opens this file.

Tables:
  loan              - owned by this service
  outbox            - loan.* events waiting to be sent to RabbitMQ (see events.py)
  removed_equipment - items this service released for removal: no new loans for them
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
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    routing_key   TEXT NOT NULL,
    body          TEXT NOT NULL,
    created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    published_at  TEXT,
    trace_context TEXT                      -- traceparent of the request that caused the event
);
-- the publisher looks for unsent rows only; sent rows stay for 7 days (see events.cleanup_outbox)
CREATE INDEX IF NOT EXISTS outbox_unsent ON outbox (id) WHERE published_at IS NULL;
-- The table keeps every loan ever made (cancelled ones as history), so it only grows. The
-- no-overlap check and the release of an item read the active loans of one item, the list reads
-- the active loans: without these indexes each of them read the whole table (checkpoint 8).
CREATE INDEX IF NOT EXISTS loan_equipment ON loan (equipment_id, status);
CREATE INDEX IF NOT EXISTS loan_active ON loan (id) WHERE status = 'active';
-- Written in the same transaction that releases an item for removal (main.release_equipment),
-- read in the transaction that creates a loan: so a loan can never be saved for an item that
-- is being removed, even if it was checked a moment earlier. Ids are never reused (AUTOINCREMENT).
CREATE TABLE IF NOT EXISTS removed_equipment (
    equipment_id INTEGER PRIMARY KEY,
    removed_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


# Tables of earlier versions that this service no longer owns or uses; removed when it starts, so an
# upgraded database holds only this service's data.
# equipment_copy: checkpoint 5's copy of the equipment catalogue. The catalogue belongs to the
# equipment-service, which this service now asks directly.
OBSOLETE = ('equipment_copy',)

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
        self.committed = threading.Event()   # wakes the publisher after a write

    def init(self) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        with one_process_at_a_time(self.path + ".init-lock"), self.connect() as conn:
            conn.execute(f"PRAGMA journal_mode={JOURNAL_MODE}")
            conn.executescript(SCHEMA)
            for table in OBSOLETE:
                conn.execute(f"DROP TABLE IF EXISTS {table}")
            # databases from before checkpoint 7 have no trace_context column yet
            if "trace_context" not in {r[1] for r in conn.execute("PRAGMA table_info(outbox)")}:
                conn.execute("ALTER TABLE outbox ADD COLUMN trace_context TEXT")

    @contextmanager
    def connect(self):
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
    def transaction(self, notify: bool = True):
        """BEGIN IMMEDIATE ... COMMIT: the overlap check, the change and its event are atomic.
        notify: wake the publisher (not for the publisher's own bookkeeping)."""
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
        if notify:
            self.committed.set()


store = Database(os.path.join(DATA_DIR, "loans.db"))
