# Checkpoint 5 – Microservice architecture

The application was one container (API + web page). It is now five containers
behind an API gateway, started together by `docker compose up -d --build`. Each
backend service has its **own database**; data a service needs from the other one
is kept as a local **copy**, updated by events through a **RabbitMQ** message broker.

```mermaid
flowchart LR
    B[Browser / CLI] -->|"http://localhost:8010 (only published port)"| G[gateway<br/>nginx]
    G -->|"/  (web page)"| F[frontend<br/>nginx, static HTML/JS]
    G -->|"/api/equipment…"| E[equipment-service<br/>FastAPI]
    G -->|"/api/loans…"| L[loan-service<br/>FastAPI]
    E --> ED[(equipment.db<br/>volume equipment-data)]
    L --> LD[(loans.db<br/>volume loan-data)]
    E <-->|"equipment.* / loan.* events"| Q{{rabbitmq}}
    L <-->|"equipment.* / loan.* events"| Q
```

| Container | Image / code | Responsibility |
|---|---|---|
| `gateway` | [`gateway/`](../gateway/) – nginx | The only entry point. Routes by URL, removes the `/api` prefix, adds `X-Request-ID`, returns JSON 503 if a service is down |
| `frontend` | [`frontend/`](../frontend/) – nginx | Serves the single-page web application |
| `equipment-service` | [`app/equipment_service.py`](../app/equipment_service.py) | Equipment catalogue: list, add, update, remove, availability search. Database `equipment.db` |
| `loan-service` | [`app/loan_service.py`](../app/loan_service.py) | Loans: create, change, cancel, and the no-overlap rule. Database `loans.db` |
| `rabbitmq` | `rabbitmq:4-management-alpine` | Message broker: carries the events between the services; management UI on http://localhost:15672 |

Both services run from the same backend image (`Dockerfile`); Compose starts a
different app in each container. Shared code: app factory and error model in
[`app/common.py`](../app/common.py), database access in [`app/db.py`](../app/db.py),
events in [`app/messaging.py`](../app/messaging.py).

## 1. Frontend and backend are separated

The web page is no longer served by the API. It runs in its own `frontend`
container and is only reachable through the gateway.

## 2. Gateway: one URL for the frontend

The frontend sends every request to `/api/...` on the address it was loaded from
([`frontend/index.html`](../frontend/index.html), `API_BASE = "/api"`). It does not know
that there are two services, what they are called, or which port they use. Only the
gateway configuration ([`gateway/default.conf`](../gateway/default.conf)) knows the
backend layout:

| Request | Goes to | As |
|---|---|---|
| `/` and any other page | `frontend:8080` | unchanged |
| `/api/equipment`, `/api/equipment/search`, `/api/equipment/{id}` | `equipment-service:8000` | `/equipment…` |
| `/api/loans`, `/api/loans/{id}`, `/api/loans/{id}/cancel` | `loan-service:8000` | `/loans…` |
| `/api/docs` | gateway | page linking to both services' docs |
| `/api/docs/equipment`, `/api/openapi/equipment.json` | `equipment-service` | unchanged |
| `/api/docs/loans`, `/api/openapi/loans.json` | `loan-service` | unchanged |
| any other `/api/...` | gateway | JSON 404 |

Moving an endpoint to another service, or splitting a service again, only means
changing the gateway configuration; the frontend and the CLI stay the same.
Every response carries an `X-Service` header naming the container that answered,
so the routing can be seen in the browser's developer tools.

The gateway resolves service names through Docker's DNS on every request, so a
restarted service is found again without restarting the gateway. If a service is
stopped, its URLs return `503 {"detail": "Service temporarily unavailable"}` while
the rest of the application keeps working.

## 3. Backend split into two containers

`equipment-service` and `loan-service` are separate containers built from the same
image. In the first step of this checkpoint they still shared one SQLite file, and
each service read the other one's table where a rule needed it:

| Service | Needs the other service's data | Why |
|---|---|---|
| loan-service | equipment | a loan may only be created for equipment that exists (404 otherwise); loans show the item's name |
| equipment-service | loans | availability search; equipment with active or upcoming loans cannot be removed (409) |

Reading another service's tables couples the services: neither can change its schema
or move to another database without breaking the other. The next step removes that.

## 4. Message queue: each service keeps a copy of the data it needs

Now every service has its **own database** on its own volume and never opens the
other one's file:

| Service | Database (volume) | Its own data | Copy of the other service's data |
|---|---|---|---|
| equipment-service | `equipment.db` (`equipment-data`) | `equipment` | `booking_copy` (loan id, equipment id, dates, status) |
| loan-service | `loans.db` (`loan-data`) | `loan` | `equipment_copy` (id, name, deleted) |

Instead of calling the other service on every request (which would make loans fail
whenever the equipment service is down), each service publishes an **event** for every
change of its own data, and the other service updates its copy from those events:

```mermaid
sequenceDiagram
    participant C as Client
    participant E as equipment-service
    participant Q as RabbitMQ
    participant L as loan-service
    C->>E: POST /api/equipment {"name": "Drill"}
    E->>E: one transaction: insert equipment + event in outbox
    E-->>C: 201 Created
    E-)Q: publish equipment.created (worker, from the outbox)
    Q-)L: deliver (queue loan-service.events)
    L->>L: upsert equipment_copy, then ack
    C->>L: POST /api/loans {"equipment_id": 1, ...}
    L->>L: check equipment_copy and overlap rule – no call to equipment-service
    L-->>C: 201 Created
    L-)Q: publish loan.created
    Q-)E: deliver (queue equipment-service.events)
    E->>E: upsert booking_copy – search and removal checks use it
```

| Event (routing key) | Published by | Consumed by | Updates |
|---|---|---|---|
| `equipment.created`, `equipment.updated`, `equipment.deleted` | equipment-service | loan-service | `equipment_copy`; on `deleted` the item's loans are removed too |
| `loan.created`, `loan.changed`, `loan.cancelled`, `loan.deleted` | loan-service | equipment-service | `booking_copy` |

**RabbitMQ setup** ([`app/messaging.py`](../app/messaging.py)): one durable topic
exchange `lending.events`; each service has its own durable queue
(`loan-service.events` bound to `equipment.*`, `equipment-service.events` bound to
`loan.*`). Messages are persistent, so they survive a broker restart, and wait in the
queue while the consuming service is down. A message that cannot be processed is sent
to the queue `lending.dead-letter` instead of being retried forever.

**Nothing is lost** (at-least-once delivery):

* *Transactional outbox* – the event is written to an `outbox` table in the **same
  transaction** as the change. A background worker in each service sends it to RabbitMQ
  (with publisher confirms) and only then marks it as sent. If RabbitMQ is down, the API
  keeps working and the events wait in the outbox.
* *Ack after commit* – a consumed message is acknowledged only after the copy was
  updated; if the service crashes first, RabbitMQ delivers it again.

**Duplicates and order do no harm** (idempotent consumers): every row has a `version`
that grows with each change, and each event carries it. A copy is only updated when the
event's version is newer than the stored one, so a redelivered or late event is ignored.
Deletions are kept as tombstones (`deleted` / status `deleted`) for the same reason.

**Eventual consistency**: for a short moment (normally a few milliseconds) after a
change, the other service may not see it yet – e.g. a loan for an item created a moment
ago can get 404. The window grows only while the broker or the consuming service is down,
and closes by itself when it is back. One rare case is handled explicitly: if an item is
removed while a loan for it is still on its way, the loan-service removes that item's
loans when `equipment.deleted` arrives, and the copies follow through `loan.deleted`.

**Upgrading from the shared database**: `python -m app.migrate equipment|loans <lending.db>`
([`app/migrate.py`](../app/migrate.py)) copies each service's own rows *and* its copy of
the other service's data from the old file, keeping ids (see the README).

## Verified

From a clean start with `docker compose up -d --build` (also automated in
[`ci/smoke-test.sh`](../ci/smoke-test.sh), run by GitHub Actions on every push):

- the web page loads through the gateway, and every workflow works (add, update,
  remove and search equipment; create, change and cancel loans; 409 on overlap);
- each response comes from the expected container (`X-Service` header);
- the loan-service accepts a loan for a new item once `equipment.created` arrived, and
  shows the item's (renamed) name from its copy; the equipment-service's search and
  removal check follow `loan.created` / `loan.cancelled`;
- **broker down**: with `rabbitmq` stopped, new equipment is still saved; the service's
  `/health` shows `"broker": "reconnecting", "outbox_pending": 1`. After
  `docker compose start rabbitmq` the worker reconnects, sends the event, and a loan
  for the new item is accepted (about 5 s later);
- **consumer down**: with `loan-service` stopped, `/api/loans` returns JSON 503 and the
  `equipment.created` event waits in the queue `loan-service.events` (1 message, 0
  consumers). After `docker compose start loan-service` it catches up within 2 s;
- after `docker compose down` and `up`, all data and the copies are still there;
- the migration imported the existing data (6 items, 7 loans) into the two new databases.
