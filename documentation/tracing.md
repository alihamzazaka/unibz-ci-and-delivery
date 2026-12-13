# Checkpoint 7 – Distributed tracing with Jaeger

Every request through the API is recorded as a **trace** in [Jaeger](https://www.jaegertracing.io/):
one timeline that shows each step the request caused, in which container, how long it took and
whether it failed. The trace follows the request through the gateway, both services and the
RabbitMQ message broker.

```mermaid
flowchart LR
    C[Client] -->|POST /api/loans| G[gateway<br/>nginx + OpenTelemetry]
    G -->|traceparent header| L[loan-service]
    L -->|traceparent header| E[equipment-service]
    L -->|traceparent in message headers| Q{{rabbitmq}} --> E
    G -. spans OTLP/gRPC .-> J[(jaeger)]
    L -. spans OTLP/HTTP .-> J
    E -. spans OTLP/HTTP .-> J
```

## Open it

```bash
docker compose up -d --build
```

* Jaeger UI: **http://localhost:16686/** → *Search* → Service `gateway` (or `loan-service`) → *Find Traces*.
* Every API response carries an `X-Trace-ID` header; open `http://localhost:16686/trace/<X-Trace-ID>`
  to see the trace of exactly that request. The gateway also writes it in its access log
  (`docker compose logs gateway`: `... request=<X-Request-ID> trace=<trace id>`).

## A trace through all services

Creating a loan (`POST /api/loans`) gives one trace with 6 spans from 3 services:

![Trace of POST /api/loans in Jaeger](jaeger-trace.png)

| Span | Service | Kind | What happened |
|---|---|---|---|
| `POST /api/loans` | gateway | server | the request enters the system; the gateway starts the trace |
| `POST /loans` | loan-service | server | the loan-service handles it |
| `GET equipment-service /equipment/{id}` | loan-service | client | direct call: does the item exist? |
| `GET /equipment/{eid}` | equipment-service | server | the equipment-service answers that call |
| `loan.created publish` | loan-service | producer | the event is sent to RabbitMQ (from the outbox) |
| `loan.created process` | equipment-service | consumer | the event arrives; `booking_copy` is updated for the search |

Removing an item (`DELETE /api/equipment/{id}`) is traced the same way in the other direction:
gateway → equipment-service → loan-service (`DELETE /internal/equipment/{eid}/loans`) →
`loan.deleted publish` → equipment-service `loan.deleted process`.

## A failed request: where and why

With the loan-service stopped, removing an item answers 503. Its trace shows at once where the
time went and which step failed: the equipment-service's call to the loan-service, after 4 s,
with the reason `host not found` (click the span to see its tags and status):

![Trace of a failed DELETE /api/equipment/3 in Jaeger](jaeger-trace-failed.png)

A retried call shows as two client spans (`retry.attempt` 1 and 2); the first one marked as an
error, e.g. `ReadTimeout`.

## How it works

| Where | How | Code |
|---|---|---|
| gateway | nginx's OpenTelemetry module (image `nginxinc/nginx-unprivileged:1.31-alpine-otel`) starts a span for every `/api/equipment…` and `/api/loans…` request and passes the W3C `traceparent` header on (`otel_trace_context propagate`) | [`gateway/nginx.conf`](../gateway/nginx.conf) |
| services, incoming requests | OpenTelemetry's FastAPI instrumentation: a server span per request, continuing the caller's `traceparent`. `/health` (polled by Docker) is left out | [`tracing.py`](../services/loan-service/loan_service/tracing.py) in each service |
| direct calls | each attempt is a client span; `traceparent` is added to the request | [`equipment_client.py`](../services/loan-service/loan_service/equipment_client.py), [`loan_client.py`](../services/equipment-service/equipment_service/loan_client.py) |
| events | the request's trace context is stored with the event in the outbox (column `trace_context`); sending it is a producer span whose context goes in the **AMQP message headers**; the consumer continues it with a consumer span. So an event that waited in the outbox or the queue still joins its request's trace | [`events.py`](../services/loan-service/loan_service/events.py), [`loan_events.py`](../services/equipment-service/equipment_service/loan_events.py) |
| export | services: OTLP/HTTP to `http://jaeger:4318` (`OTEL_EXPORTER_OTLP_ENDPOINT` in [docker-compose.yml](../docker-compose.yml)), in batches in the background; gateway: OTLP/gRPC to `jaeger:4317` | |
| jaeger | `jaegertracing/jaeger:2.23.0` all-in-one: receives the spans, keeps them in memory, UI on port 16686 (this computer only) | [docker-compose.yml](../docker-compose.yml) |

Each span carries the gateway's `X-Request-ID` as `request.id`, and the ids of the loan or item
(`loan.id`, `equipment.id`), so a trace can also be found by those in Jaeger's search (*Tags*).

**Tracing never breaks the application:** spans are sent in the background; if Jaeger is down they
are dropped. Verified: with `jaeger` stopped, loans are still created in about 30 ms.

## Tests

* Each service on its own (spans are collected in memory instead of being sent to Jaeger): a
  request continues the caller's trace; the direct call is a child client span and sends
  `traceparent` to the other service; a retry is a second span and the failed one is marked as an
  error, a 409 answer is not; the event's producer span is a child of the request, and its context
  is in the message headers; the consumer continues that trace; `/health` is not traced.
* Both services together ([`tests/test_system.py`](../tests/test_system.py)): creating a loan and
  removing an item are each **one trace through both services**, with every parent–child link
  checked (server → client → server, and server → producer → consumer).
* Real RabbitMQ ([`tests/test_rabbitmq.py`](../tests/test_rabbitmq.py)): the consumer span has the
  trace id the client received in `X-Trace-ID`, so the context really travelled in the AMQP headers.
* The running stack ([`ci/smoke-test.sh`](../ci/smoke-test.sh), GitHub Actions on every push):
  reads both traces back from Jaeger's API and checks that they contain the gateway, both services
  and the RabbitMQ publish and process spans.
