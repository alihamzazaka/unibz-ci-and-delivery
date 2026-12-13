"""Asynchronous communication: loan.* events from the loan-service, through RabbitMQ.

Loans change often (created, changed, cancelled many times a day), and the availability
search needs them on every request. Instead of asking the loan-service each time, this
service keeps booking_copy, a local copy of the booked dates, updated by events:

  exchange lending.events (topic) --loan.*--> queue equipment-service.events --> apply()

* The queue is durable and messages are persistent: while this service is down the
  events wait in RabbitMQ, and are processed when it is back.
* A message is acknowledged only after booking_copy was committed (at-least-once).
* apply() is idempotent: each event carries the loan's version; an event that is not
  newer than the stored row (a duplicate or a late one) changes nothing.
* A temporary database error (e.g. the file is locked) puts the message back in the queue
  to be tried again a second later; a message that can never be processed (not a valid
  loan event) goes to the queue lending.dead-letter.
* Log lines name the request_id carried by the event, i.e. the HTTP request that caused it.
* The event format is documented in documentation/asyncapi-loan-events.yaml.
* Tracing: the message headers carry the trace context of the loan-service's PRODUCER span;
  processing a message is a CONSUMER span in that same trace (see handle()).
* If RabbitMQ is unreachable the API keeps working (the search may be slightly out of
  date) and the consumer reconnects with back-off.
"""
import json
import logging
import os
import sqlite3
import threading
import time

from opentelemetry.trace import SpanKind

from .db import Database
from .tracing import extract, tracer

EXCHANGE = "lending.events"
DEAD_LETTER = "lending.dead-letter"
QUEUE_PREFIX = ""                 # tests use their own queues
BINDING = "loan.*"
log = logging.getLogger("uvicorn.error")
logging.getLogger("pika").setLevel(logging.CRITICAL)   # one warning per retry below is enough


def apply(store: Database, loan: dict) -> None:
    """Upsert one loan event into booking_copy, unless we already have this or a newer version."""
    with store.transaction() as conn:
        conn.execute(
            """INSERT INTO booking_copy (loan_id, equipment_id, date_from, date_to, status, version)
               VALUES (:id, :equipment_id, :date_from, :date_to, :status, :version)
               ON CONFLICT (loan_id) DO UPDATE SET equipment_id = excluded.equipment_id,
                 date_from = excluded.date_from, date_to = excluded.date_to,
                 status = excluded.status, version = excluded.version
               WHERE excluded.version > booking_copy.version""", loan)


def handle(store: Database, routing_key: str, body: bytes, headers: dict | None) -> None:
    """Process one loan event as a CONSUMER span that continues the producer's trace.
    Raises if it cannot be applied (the caller decides: retry or dead-letter)."""
    with tracer.start_as_current_span(
            f"{routing_key} process", context=extract(headers), kind=SpanKind.CONSUMER,
            attributes={"messaging.system": "rabbitmq", "messaging.operation.type": "process",
                        "messaging.destination.name": f"{QUEUE_PREFIX}equipment-service.events",
                        "messaging.rabbitmq.destination.routing_key": routing_key}) as span:
        loan = json.loads(body)
        span.set_attribute("loan.id", loan.get("id", -1) if isinstance(loan, dict) else -1)
        apply(store, loan)


def _describe(body: bytes) -> tuple:
    """(loan id, request id) for log lines, as far as the body can be read."""
    try:
        loan = json.loads(body)
        return loan.get("id"), loan.get("request_id") or "-"
    except Exception:
        return None, "-"


class Consumer(threading.Thread):
    def __init__(self, url: str, store: Database):
        super().__init__(name="loan-events-consumer", daemon=True)
        self.url, self.store = url, store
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
                log.warning("equipment-service: message broker unavailable (%s); retrying in %.0fs",
                            type(exc).__name__, delay)
                self.stopping.wait(delay)
                delay = min(delay * 2, 10)

    def _session(self) -> None:
        import pika

        conn = pika.BlockingConnection(pika.URLParameters(self.url))
        queue = f"{QUEUE_PREFIX}equipment-service.events"
        try:
            ch = conn.channel()
            ch.exchange_declare(EXCHANGE, "topic", durable=True)
            ch.exchange_declare(DEAD_LETTER, "fanout", durable=True)
            ch.queue_declare(DEAD_LETTER, durable=True)
            ch.queue_bind(DEAD_LETTER, DEAD_LETTER)
            ch.queue_declare(queue, durable=True, arguments={"x-dead-letter-exchange": DEAD_LETTER})
            ch.queue_bind(queue, EXCHANGE, BINDING)
            ch.basic_qos(prefetch_count=20)
            ch.basic_consume(queue, self._on_message)
            self.connected = True
            log.info("equipment-service: connected to the message broker, consuming %s", queue)
            while not self.stopping.is_set():
                conn.process_data_events(time_limit=0.5)
        finally:
            self.connected = False
            if conn.is_open:
                conn.close()

    def _on_message(self, ch, method, props, body) -> None:
        try:
            handle(self.store, method.routing_key, body, getattr(props, "headers", None))
        except sqlite3.OperationalError as exc:      # temporary (locked, busy): try again
            log.warning("equipment-service: %s for loan %s (request %s) not applied (%s); retrying",
                        method.routing_key, *_describe(body), exc)
            time.sleep(1)
            ch.basic_nack(method.delivery_tag, requeue=True)
        except Exception:                            # never processable: keep it aside for a human
            log.exception("equipment-service: could not process %s (request %s); moved to %s",
                          method.routing_key, _describe(body)[1], DEAD_LETTER)
            ch.basic_nack(method.delivery_tag, requeue=False)
        else:
            ch.basic_ack(method.delivery_tag)


def start_consumer(store: Database) -> Consumer | None:
    """Start consuming if RABBITMQ_URL is set (it is in Docker Compose; unit tests run without it)."""
    url = os.getenv("RABBITMQ_URL")
    if not url:
        return None
    consumer = Consumer(url, store)
    consumer.start()
    return consumer
