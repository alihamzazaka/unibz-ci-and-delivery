"""Events between the services, through a RabbitMQ message broker.

Why: each service has its own database, but some rules need the other service's data
(a loan needs the equipment to exist; removing equipment needs to know its loans).
Instead of calling the other service on every request, each service keeps a local
*copy* of what it needs, updated by events:

    equipment-service --equipment.created/updated/deleted--> loan-service   (equipment_copy)
    loan-service      --loan.created/changed/cancelled/deleted--> equipment-service (booking_copy)

How:
* publish(): the event is written to the `outbox` table in the same transaction as the
  change, so a change is never saved without its event (and vice versa).
* Worker: one background thread per service. It sends outbox rows to the topic exchange
  `lending.events` (publisher confirms, persistent messages) and consumes the service's
  own durable queue, calling the service's event handler; the message is acknowledged
  only after the handler committed. Delivery is at-least-once, so handlers are
  idempotent: every event carries the entity's version and older/duplicate versions are
  ignored. A message that cannot be processed goes to the queue `lending.dead-letter`.
* If the broker is unreachable the API keeps working; events wait in the outbox and the
  worker reconnects with back-off.
"""
import json
import logging
import os
import threading
import time
from typing import Callable

from .db import Database

EXCHANGE = "lending.events"
DEAD_LETTER = "lending.dead-letter"
QUEUE_PREFIX = ""                          # tests use their own queues
log = logging.getLogger("uvicorn.error")   # same output as uvicorn's own messages
logging.getLogger("pika").setLevel(logging.CRITICAL)   # one warning per retry below is enough

Handler = Callable[[str, dict], None]


def publish(conn, routing_key: str, event: dict) -> None:
    """Record an event; call inside the transaction that makes the change."""
    conn.execute("INSERT INTO outbox (routing_key, body) VALUES (?, ?)", (routing_key, json.dumps(event)))


def pending(database: Database) -> int:
    with database.connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM outbox WHERE published_at IS NULL").fetchone()[0]


def drain_outbox(database: Database, send: Callable[[str, str], None], batch: int = 100) -> int:
    """Pass unpublished events, oldest first, to send(routing_key, body).

    A row is marked as published only after send() returned, so nothing is lost if
    sending fails (it may be sent twice, which consumers tolerate). Returns the count.
    """
    with database.connect() as conn:
        rows = conn.execute("SELECT id, routing_key, body FROM outbox WHERE published_at IS NULL "
                            "ORDER BY id LIMIT ?", (batch,)).fetchall()
        for r in rows:
            send(r["routing_key"], r["body"])
            conn.execute("UPDATE outbox SET published_at = CURRENT_TIMESTAMP WHERE id = ?", (r["id"],))
        conn.execute("DELETE FROM outbox WHERE published_at < datetime('now', '-7 days')")
    return len(rows)


class Worker(threading.Thread):
    """Outbox relay + queue consumer for one service, on a single broker connection."""

    def __init__(self, url: str, service: str, database: Database, subscribes: list[str], handle: Handler):
        super().__init__(name=f"{service}-messaging", daemon=True)
        self.url, self.service, self.database = url, service, database
        self.subscribes, self.handle = subscribes, handle
        self.stopping = threading.Event()
        self.connected = False

    def stop(self) -> None:
        self.stopping.set()
        self.join(timeout=5)

    def run(self) -> None:
        delay = 1.0
        while not self.stopping.is_set():
            try:
                self._session()
                delay = 1.0
            except Exception as exc:   # broker down or connection lost: retry with back-off
                self.connected = False
                log.warning("%s: message broker unavailable (%s); retrying in %.0fs",
                            self.service, type(exc).__name__, delay)
                self.stopping.wait(delay)
                delay = min(delay * 2, 30)

    def _session(self) -> None:
        import pika   # only needed when a broker is configured

        conn = pika.BlockingConnection(pika.URLParameters(self.url))
        queue = f"{QUEUE_PREFIX}{self.service}.events"
        try:
            ch = conn.channel()
            ch.exchange_declare(EXCHANGE, "topic", durable=True)
            ch.exchange_declare(DEAD_LETTER, "fanout", durable=True)
            ch.queue_declare(DEAD_LETTER, durable=True)
            ch.queue_bind(DEAD_LETTER, DEAD_LETTER)
            ch.queue_declare(queue, durable=True, arguments={"x-dead-letter-exchange": DEAD_LETTER})
            for key in self.subscribes:
                ch.queue_bind(queue, EXCHANGE, key)
            ch.confirm_delivery()          # basic_publish returns only once the broker has the message
            ch.basic_qos(prefetch_count=20)
            ch.basic_consume(queue, self._on_message)
            self.connected = True
            log.info("%s: connected to the message broker, consuming %s", self.service, queue)

            props = pika.BasicProperties(content_type="application/json", delivery_mode=2, app_id=self.service)

            def send(key: str, body: str) -> None:
                ch.basic_publish(EXCHANGE, key, body, properties=props)

            last_drain = 0.0
            while not self.stopping.is_set():
                conn.process_data_events(time_limit=0.1)
                # after every commit (or every 2 s, for events left from a broker outage)
                if self.database.committed.is_set() or time.monotonic() - last_drain > 2:
                    self.database.committed.clear()
                    last_drain = time.monotonic()
                    while drain_outbox(self.database, send):
                        pass
        finally:
            self.connected = False
            if conn.is_open:
                conn.close()

    def _on_message(self, ch, method, _props, body) -> None:
        try:
            self.handle(method.routing_key, json.loads(body))
        except Exception:
            log.exception("%s: could not process %s; moved to %s", self.service, method.routing_key, DEAD_LETTER)
            ch.basic_nack(method.delivery_tag, requeue=False)
        else:
            ch.basic_ack(method.delivery_tag)


def start_worker(service: str, database: Database, subscribes: list[str], handle: Handler) -> Worker | None:
    """Start the worker if RABBITMQ_URL is set (it is in Docker Compose; unit tests run without it)."""
    url = os.getenv("RABBITMQ_URL")
    if not url:
        return None
    worker = Worker(url, service, database, subscribes, handle)
    worker.start()
    return worker
