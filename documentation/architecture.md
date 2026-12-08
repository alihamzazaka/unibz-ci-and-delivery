# Checkpoint 5 – Microservice architecture

The application was one container (API + web page). It is now four containers
behind an API gateway, started together by `docker compose up -d --build`.

```mermaid
flowchart LR
    B[Browser / CLI] -->|"http://localhost:8010 (only published port)"| G[gateway<br/>nginx]
    G -->|"/  (web page)"| F[frontend<br/>nginx, static HTML/JS]
    G -->|"/api/equipment…"| E[equipment-service<br/>FastAPI]
    G -->|"/api/loans…"| L[loan-service<br/>FastAPI]
    E --> D[(SQLite<br/>volume lending-data)]
    L --> D
```

| Container | Image / code | Responsibility |
|---|---|---|
| `gateway` | [`gateway/`](../gateway/) – nginx | The only entry point. Routes by URL, removes the `/api` prefix, adds `X-Request-ID`, returns JSON 503 if a service is down |
| `frontend` | [`frontend/`](../frontend/) – nginx | Serves the single-page web application |
| `equipment-service` | [`app/equipment_service.py`](../app/equipment_service.py) | Equipment catalogue: list, add, update, remove, availability search |
| `loan-service` | [`app/loan_service.py`](../app/loan_service.py) | Loans: create, change, cancel, and the no-overlap rule |

Both services run from the same backend image (`Dockerfile`); Compose starts a
different app in each container. Shared code (app factory, error model, database
access) is in [`app/common.py`](../app/common.py) and [`app/db.py`](../app/db.py).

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

## 3. Backend split into two containers, same database

`equipment-service` and `loan-service` mount the same volume `lending-data` and use
the same SQLite file `/data/lending.db`. Writes use `BEGIN IMMEDIATE` and a lock
timeout, so the two processes take turns instead of corrupting data.

Because the database is shared, each service still reads the other's table where a
rule needs it:

| Service | Reads the other service's data | Why |
|---|---|---|
| loan-service | `equipment` table | a loan may only be created for equipment that exists (404 otherwise) |
| equipment-service | `loan` table | availability search; equipment with active or upcoming loans cannot be removed (409) |

This is the coupling that the next step removes.

## 4. Next step: a message queue keeps a copy of the data

With a database per service, the loan service can no longer read the `equipment`
table. Instead of calling the equipment service on every request (which would make
loans fail whenever the equipment service is down), it keeps its **own copy** of the
data it needs, kept up to date by events on a message queue (e.g. RabbitMQ):

```mermaid
sequenceDiagram
    participant E as equipment-service
    participant Q as message queue
    participant L as loan-service
    E->>E: save equipment in its own DB
    E-)Q: publish EquipmentCreated {id, name}
    Q-)L: deliver event
    L->>L: upsert into its local equipment copy
    Note over L: POST /loans checks the local copy:<br/>no call to equipment-service needed
```

| Event | Published by | Consumer keeps |
|---|---|---|
| `EquipmentCreated`, `EquipmentUpdated`, `EquipmentDeleted` | equipment-service | loan-service: table `equipment_copy (id, name)` |
| `LoanCreated`, `LoanChanged`, `LoanCancelled` | loan-service | equipment-service: table `booking_copy (loan_id, equipment_id, date_from, date_to)` for search and removal checks |

The copies are *eventually consistent*: for a short moment after a change, the other
service may not see it yet. Events are processed idempotently (upsert by id), so
receiving one twice does no harm.

## Verified

From a clean start with `docker compose up -d --build` (also automated in
[`ci/smoke-test.sh`](../ci/smoke-test.sh), run by GitHub Actions on every push):

- the web page loads through the gateway, and every workflow works (add, update,
  remove and search equipment; create, change and cancel loans; 409 on overlap);
- each response comes from the expected container (`X-Service` header);
- the equipment service sees loans written by the loan service (shared database);
- with `loan-service` stopped, `/api/loans` returns JSON 503 while `/api/equipment`
  still works; after `docker compose start loan-service` it answers again;
- after `docker compose down` and `up`, all data is still there.
