# Architecture – microservices (checkpoints 5 and 6)

Five containers behind an API gateway, started together by `docker compose up -d --build`.
The two backend services are **separate projects**: each has its own folder, code,
`Dockerfile`, dependencies, tests and **database**. They communicate in two ways:
through **RabbitMQ** for data that changes often (loans), and **directly over HTTP** for
the rare actions on equipment. The code review behind this design is in
[`code-review.md`](code-review.md).

```mermaid
flowchart LR
    B[Browser / CLI] -->|"http://localhost:8010 (only published port)"| G[gateway<br/>nginx]
    G -->|"/  (web page)"| F[frontend<br/>nginx, static HTML/JS]
    G -->|"/api/equipment…"| E[equipment-service<br/>FastAPI]
    G -->|"/api/loans…"| L[loan-service<br/>FastAPI]
    E --> ED[(equipment.db<br/>volume equipment-data)]
    L --> LD[(loans.db<br/>volume loan-data)]
    L -->|"loan.* events (frequent)"| Q{{rabbitmq}}
    Q -->|"queue equipment-service.events"| E
    L -.->|"GET /equipment/{id} (rare: new loan)"| E
    E -.->|"DELETE /internal/equipment/{id}/loans (rare: remove item)"| L
```

| Container | Built from | Responsibility |
|---|---|---|
| `gateway` | [`gateway/`](../gateway/) – nginx with OpenTelemetry | The only entry point. Routes by URL, removes the `/api` prefix, adds `X-Request-ID`, starts the trace of each API request, returns JSON 503 if a service cannot be reached |
| `frontend` | [`frontend/`](../frontend/) – nginx | Serves the single-page web application |
| `equipment-service` | [`services/equipment-service/`](../services/equipment-service/) | Equipment catalogue: list, add, update, remove, availability search. Database `equipment.db` |
| `loan-service` | [`services/loan-service/`](../services/loan-service/) | Loans: create, change, cancel, and the no-overlap rule. Database `loans.db` |
| `rabbitmq` | `rabbitmq:4-management-alpine` | Message broker for the loan events; management UI on http://localhost:15672 |
| `jaeger` | `jaegertracing/jaeger:2.23.0` | Collects the trace spans of gateway and services; UI on http://localhost:16686 ([tracing.md](tracing.md)) |

## Each service is a separate project

```
services/equipment-service/            services/loan-service/
  Dockerfile        own image            Dockerfile        own image
  requirements.txt  own dependencies     requirements.txt  own dependencies
  pytest.ini, tests/  own tests          pytest.ini, tests/  own tests
  equipment_service/                     loan_service/
    main.py         REST API               main.py         REST API (+ internal API)
    db.py           equipment.db           db.py           loans.db (loan, outbox, removed_equipment)
    loan_events.py  RabbitMQ consumer      events.py       outbox + RabbitMQ publisher
    loan_client.py  direct HTTP calls      equipment_client.py  direct HTTP calls
```

There is no shared code: neither package imports the other one, and a service's image
contains only its own package (`/srv/equipment_service` or `/srv/loan_service`). A test
([`tests/test_project.py`](../tests/test_project.py)) fails if one service imports the
other's code or names the other's database file. Each service can be built, tested and
started on its own:

```powershell
cd services/loan-service
pip install -r requirements.txt pytest
pytest                                  # the equipment-service is replaced by a stub
docker build -t loan-service .
```

## Gateway: one URL for the frontend

The frontend sends every request to `/api/...` on the address it was loaded from
([`frontend/index.html`](../frontend/index.html), `API_BASE = "/api"`). Only the gateway
configuration ([`gateway/default.conf`](../gateway/default.conf)) knows the backend layout:

| Request | Goes to | As |
|---|---|---|
| `/` and any other page | `frontend:8080` | unchanged |
| `/api/equipment`, `/api/equipment/search`, `/api/equipment/{id}` | `equipment-service:8000` | `/equipment…` |
| `/api/loans`, `/api/loans/{id}`, `/api/loans/{id}/cancel` | `loan-service:8000` | `/loans…` |
| `/api/docs`, `/api/docs/equipment`, `/api/docs/loans`, `/api/openapi/*.json` | gateway / the service | API documentation |
| any other `/api/...` (including `/api/internal/...`) | gateway | JSON 404 |

The internal API used between the services (`/internal/...`) is **not routed**, so it can
only be called inside the Docker network. Every response carries an `X-Trace-ID` (its trace in
Jaeger, see [tracing.md](tracing.md)) and an `X-Service` header
naming the container that answered, and an `X-Request-ID` that the services pass on to
each other and write into their logs.
The gateway keeps its connections to the two services open and reuses them, with a new one after
every 100 requests, so the requests spread over all of a service's worker processes (below). Opening a
connection per request ran out of local ports under load ([performance.md](performance.md), section 6).

## Data ownership: one database per service

| Service | Database (volume) | Its own data | Kept from the other service |
|---|---|---|---|
| equipment-service | `equipment.db` (`equipment-data`) | `equipment` | `booking_copy`: booked dates of each loan, from loan events |
| loan-service | `loans.db` (`loan-data`) | `loan`, `outbox` (events not yet sent), `removed_equipment` (items released for removal) | nothing; asks the equipment-service directly |

A service never opens the other one's file; each volume is mounted into one container only.
Both databases use SQLite's write-ahead log (checkpoint 8), so reading never waits for a write;
with the default rollback journal, every commit locked out all readers, which limited the loan-service
under load ([performance.md](performance.md)).

**Worker processes.** Each service runs several uvicorn worker processes on its one database file
(`WEB_CONCURRENCY`; `EQUIPMENT_WORKERS` and `LOAN_WORKERS` in `docker-compose.yml`, 2 each by default),
because one Python process uses at most about one core. Within a process, write transactions take turns
on a lock, so they do not sleep in SQLite's busy wait. Each equipment-service process consumes loan events
from the same queue. In the loan-service only the process holding a file lock sends the outbox's events;
the others stand by and one takes over if it ends. Lists are built as JSON by SQLite in one value.
Measurements and reasons: [performance.md](performance.md), section 6.
Tables of earlier versions that a service no longer owns (checkpoint 5's `equipment_copy`, the
equipment-service's old `outbox`) are dropped when it starts, so an upgraded database holds only
the service's own data too.
`loan.equipment_id` refers to an item in the other service, so there is no foreign key:
the reference is checked by a direct call when the loan is created.

## Communication: RabbitMQ for frequent changes, direct calls for rare ones

| What | How often | How | Why |
|---|---|---|---|
| Loan created, changed, cancelled, deleted | often (every loan) | **RabbitMQ**: `loan.*` events → `booking_copy` in the equipment-service | the search needs the booked dates of *all* loans; with a local copy it answers without calling the loan-service, and keeps working when the loan-service is down |
| Does item *N* exist? (new loan) | rarely changes (catalogue) | **direct** `GET /equipment/{id}` from the loan-service | the catalogue changes rarely, so a copy (and events for it) is not worth it; the answer is always current |
| Remove item *N* | rare | **direct** `DELETE /internal/equipment/{id}/loans` from the equipment-service | needs an exact answer at that moment (a loan created a second ago counts), which an eventually consistent copy cannot give |

```mermaid
sequenceDiagram
    participant C as Client
    participant L as loan-service
    participant E as equipment-service
    participant Q as RabbitMQ
    C->>L: POST /api/loans {"equipment_id": 1, ...}
    L->>E: GET /equipment/1 (timeout 1 s connect, 3 s answer; one retry)
    E-->>L: 200
    L->>L: one transaction: overlap check, insert loan + loan.created in outbox
    L-->>C: 201 Created
    L-)Q: publish loan.created (worker, from the outbox, publisher confirms)
    Q-)E: deliver (queue equipment-service.events)
    E->>E: upsert booking_copy, then ack – the search uses it
    C->>E: DELETE /api/equipment/1
    E->>L: DELETE /internal/equipment/1/loans
    L-->>E: 409 (active loan) – or 200 and loan.deleted events
    E-->>C: 409 – or 204 after deleting the item
```

**Direct calls** ([`loan_client.py`](../services/equipment-service/equipment_service/loan_client.py),
[`equipment_client.py`](../services/loan-service/loan_service/equipment_client.py)):
1 s to connect, 3 s for the answer. Both calls are idempotent, so after a network error,
a timeout or a 5xx answer they are tried once more (not when the host name is unknown,
i.e. the container is stopped). Then the API answers **503 with an explanation, and
changes nothing**: no loan is saved, no item is removed. The call is made outside the
database transaction, so no lock is held while waiting for the network.
*Bulkhead* (checkpoint 8): at most 10 requests wait for the other service at the same time; a further
request gets the same 503 at once. Each service runs its endpoints on one pool of 40 threads, so without
this limit a slow (not stopped) service took all of them, and requests that do not need it failed too.
The load test found this at 5,000 users ([performance.md](performance.md)).

**Removing while creating**: the loan-service records an item it released for removal in
`removed_equipment`, in the same transaction, and `create_loan` refuses (404) a loan for such an
item inside its own transaction. So a loan that was checked a moment before the removal can never
be saved after it: one of the two transactions always sees the other.

**Events** ([`events.py`](../services/loan-service/loan_service/events.py),
[`loan_events.py`](../services/equipment-service/equipment_service/loan_events.py)):
one durable topic exchange `lending.events`; the queue `equipment-service.events` is bound
to `loan.*`. The message format is a contract,
[`asyncapi-loan-events.yaml`](asyncapi-loan-events.yaml), checked by a system test; each event
carries the `request_id` of the request that caused it. Messages are persistent and wait in the queue while the equipment-service is
down. Nothing is lost and duplicates do no harm:

* *Transactional outbox* – the event is written to `outbox` in the **same transaction** as
  the loan. A worker sends it to RabbitMQ (publisher confirms, `mandatory`) and only then
  marks it as sent, one commit per batch of up to 100 events. If RabbitMQ is down, loans can
  still be created; the events wait.
* *Ack after commit* – the equipment-service acknowledges a message only after
  `booking_copy` was updated. After a temporary database error the message goes back into the
  queue and is tried again; only a message that can never be processed goes to `lending.dead-letter`.
* *Idempotent consumer* – each loan has a `version` that grows with every change; the copy
  is only updated by a newer version, so a redelivered or late event is ignored.

**Eventual consistency**: the search may show an item as free for a few milliseconds after
it was loaned (longer while RabbitMQ or the equipment-service is down, or while the equipment-service
is overloaded: the load test measured how long, see [performance.md](performance.md)). This affects
only the search; the overlap rule is checked by the loan-service on its own data, and the
removal check asks the loan-service directly, so both are always exact.

## When a service is down

| Stopped | Still works | Answers 503 (nothing changed) | After restart |
|---|---|---|---|
| loan-service | everything on equipment, search (from `booking_copy`) | `/api/loans…` (gateway); removing an item (equipment-service: "unknown whether it has loans") | works at once |
| equipment-service | listing, changing, cancelling loans | `/api/equipment…` (gateway); creating a loan ("equipment cannot be checked") | loan events waiting in the queue are delivered within seconds |
| rabbitmq | everything | – | loan events waiting in the outbox are sent; the search catches up |

## Verified

From a clean start (`docker compose up -d --build --wait`), also automated in
[`ci/smoke-test.sh`](../ci/smoke-test.sh) on every push:

- the web page and every workflow work through the gateway; `X-Service` shows the container;
- a loan for an unknown item gets 404 at once (direct check); the search stops offering a
  loaned item once `loan.created` arrived; removal gives 409 while a loan is active and 204
  right after it was cancelled (direct check, no waiting for events);
- `/api/internal/...` returns 404 through the gateway;
- after an item was released for removal, a new loan for it gets 404 (no loan for a removed item);
- the `X-Request-ID` a client receives for a new loan is the `request_id` inside its `loan.created` event;
- with `loan-service` stopped: equipment list 200, removal 503 with the explanation above
  after about 4 s (Docker's DNS needs that long to report the stopped container); with
  `equipment-service` stopped: loan list 200, new loan 503; both work again after `start`;
- the warning in the log names the request: `loan-service call failed (host not found),
  attempt 1, request 5d287c30…` – the same `X-Request-ID` the client received;
- each image contains only its own package and runs as user 1000.
