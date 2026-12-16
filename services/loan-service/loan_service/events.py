"""Asynchronous communication: loan.* events to RabbitMQ, through a transactional outbox.

Loans change often; the equipment-service needs the booked dates for every availability
search, so it keeps its own copy, updated from these events (see its loan_events.py).

  loan.created / loan.changed / loan.cancelled / loan.deleted
  body: {id, equipment_id, borrower, date_from, date_to, status, version, request_id}
  (the contract: documentation/asyncapi-loan-events.yaml; request_id links the event to the
  HTTP request that caused it, for tracing)

* publish() writes the event to the outbox table in the same transaction as the change,
  so a change is never saved without its event.
* The Publisher thread sends outbox rows to the topic exchange lending.events with
  publisher confirms and persistent messages, and marks a row as sent only after the
  broker confirmed it (at-least-once; consumers ignore duplicates by version).
* mandatory=True: if no queue is bound yet (the equipment-service never started), the
  broker returns the message and it stays in the outbox until it can be delivered.
* If RabbitMQ is down the API keeps working; the events wait in the outbox and the
  publisher reconnects with back-off.
* Tracing: publish() stores the trace context of the request in the outbox row; sending the
  event is a PRODUCER span in that trace, and its context goes along in the message headers,
  so the equipment-service's processing joins the same trace (even if the event waited).
* Several worker processes (WEB_CONCURRENCY): every process writes events to the outbox, but
  only one sends them, the one holding a file lock; the others stand by and one of them takes
  over if that process ends (the operating system releases its lock). That process does not see
  the other processes' commits, so it then looks for new events every 0.2 s.
"""
import json
import logging
import os
import threading
import time
from typing import Callable

from opentelemetry.trace import SpanKind

from .db import Database
from .tracing import extract, inject, tracer

EXCHANGE = "lending.events"
# how often to look for events without a wake-up: rows left from an outage, or with several
# worker processes the events the other processes wrote
POLL_SECONDS = 2.0 if int(os.getenv("WEB_CONCURRENCY", "1")) <= 1 else 0.2
STANDBY_RETRY_SECONDS = 5
log = logging.getLogger("uvicorn.error")
logging.getLogger("pika").setLevel(logging.CRITICAL)


def publish(conn, routing_key: str, loan: dict) -> None:
    """Record an event; call inside the transaction that makes the change."""
    conn.execute("INSERT INTO outbox (routing_key, body, trace_context) VALUES (?, ?, ?)",
                 (routing_key, json.dumps(loan), json.dumps(inject({}))))


def pending(store: Database) -> int:
    with store.connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM outbox WHERE published_at IS NULL").fetchone()[0]


def drain_outbox(store: Database, send: Callable[[str, str, dict], None], batch: int = 100) -> int:
    """Pass unsent events, oldest first, to send(routing_key, body, headers); a row is marked as
    sent only after send() returned, so nothing is lost if sending fails. Returns the count.
    Each send is a PRODUCER span in the trace of the request that caused the event; headers
    carry that span's context to the consumer.
    The sent rows of a batch are marked in one transaction: one commit per batch instead of one
    per event, so a backlog after a broker outage does not hold the database lock for minutes."""
    with store.connect() as conn:
        rows = conn.execute("SELECT id, routing_key, body, trace_context FROM outbox WHERE published_at IS NULL "
                            "ORDER BY id LIMIT ?", (batch,)).fetchall()
    sent = []
    try:
        for r in rows:
            parent = extract(json.loads(r["trace_context"] or "{}"))
            with tracer.start_as_current_span(
                    f"{r['routing_key']} publish", context=parent, kind=SpanKind.PRODUCER,
                    attributes={"messaging.system": "rabbitmq", "messaging.operation.type": "send",
                                "messaging.destination.name": EXCHANGE,
                                "messaging.rabbitmq.destination.routing_key": r["routing_key"],
                                "messaging.message.id": str(r["id"]),
                                "loan.id": json.loads(r["body"]).get("id")}):
                send(r["routing_key"], r["body"], inject({}))
            sent.append((r["id"],))
    finally:      # also when a send failed: the events before it did reach the broker
        if sent:
            with store.transaction(notify=False) as conn:
                conn.executemany("UPDATE outbox SET published_at = CURRENT_TIMESTAMP WHERE id = ?", sent)
    return len(rows)


def cleanup_outbox(store: Database) -> None:
    """Remove events sent more than 7 days ago (kept that long to look into problems)."""
    with store.transaction(notify=False) as conn:
        conn.execute("DELETE FROM outbox WHERE published_at < datetime('now', '-7 days')")


class Publisher(threading.Thread):
    def __init__(self, url: str, store: Database):
        super().__init__(name="loan-events-publisher", daemon=True)
        self.url, self.store = url, store
        self.stopping = threading.Event()
        self.connected = False
        self.standby = False        # another worker process sends the events
        self._lock_file = None

    def stop(self) -> None:
        self.stopping.set()
        self.store.committed.set()
        self.join(timeout=5)
        if self._lock_file:
            self._lock_file.close()         # releases the lock: another process may take over

    def _take_turn(self) -> bool:
        """Wait until this process holds the publisher lock (at once if it is the only process).
        Returns False if the service stops first. Without fcntl (Windows, unit tests): one process."""
        try:
            import fcntl
        except ImportError:
            return True
        self._lock_file = open(self.store.path + ".publisher-lock", "a")
        while not self.stopping.is_set():
            try:
                fcntl.flock(self._lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.standby = False
                return True
            except BlockingIOError:
                self.standby = True
                self.stopping.wait(STANDBY_RETRY_SECONDS)
        return False

    def run(self) -> None:
        if not self._take_turn():
            return
        delay = 1.0
        while not self.stopping.is_set():
            try:
                self._session()
                delay = 1.0
            except Exception as exc:   # broker down or connection lost: retry with back-off
                self.connected = False
                log.warning("loan-service: message broker unavailable (%s); retrying in %.0fs",
                            type(exc).__name__, delay)
                self.stopping.wait(delay)
                delay = min(delay * 2, 10)

    def _session(self) -> None:
        import pika

        conn = pika.BlockingConnection(pika.URLParameters(self.url))
        try:
            ch = conn.channel()
            ch.exchange_declare(EXCHANGE, "topic", durable=True)
            ch.confirm_delivery()          # basic_publish returns only once the broker has the message
            self.connected = True
            log.info("loan-service: connected to the message broker, publishing to %s", EXCHANGE)
            def send(key: str, body: str, headers: dict) -> None:
                props = pika.BasicProperties(content_type="application/json", delivery_mode=2,
                                             app_id="loan-service", headers=headers)   # traceparent
                ch.basic_publish(EXCHANGE, key, body, properties=props, mandatory=True)

            cleaned = 0.0
            while not self.stopping.is_set():
                # wake up after every commit, or every POLL_SECONDS for events left from an outage
                # (or written by the other worker processes)
                self.store.committed.wait(POLL_SECONDS)
                self.store.committed.clear()
                try:
                    while drain_outbox(self.store, send):
                        pass
                    if time.monotonic() - cleaned > 3600:      # hourly, not after every batch
                        cleanup_outbox(self.store)
                        cleaned = time.monotonic()
                except pika.exceptions.UnroutableError:
                    log.warning("loan-service: no queue bound for loan events yet; keeping them in the outbox")
                    time.sleep(2)
                conn.process_data_events(time_limit=0)   # heartbeats
        finally:
            self.connected = False
            if conn.is_open:
                conn.close()


def start_publisher(store: Database) -> Publisher | None:
    """Start publishing if RABBITMQ_URL is set (it is in Docker Compose; unit tests run without it)."""
    url = os.getenv("RABBITMQ_URL")
    if not url:
        return None
    publisher = Publisher(url, store)
    publisher.start()
    return publisher
