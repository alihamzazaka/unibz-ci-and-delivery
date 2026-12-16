# Equipment Lending (CI & Delivery – Project 2)

Backend for lending equipment: manage equipment, create/change/cancel loans, search equipment
available in a date range, and reject overlapping loans. Web application, REST API (FastAPI) and
command-line client; data is stored in SQLite so it survives restarts.

## Architecture (microservices)
```
browser / CLI ──> gateway (nginx, :8010) ──┬──> frontend           (web page)
                                           ├──> equipment-service  /api/equipment…  ── equipment.db
                                           └──> loan-service       /api/loans…      ── loans.db
   loan-service ── loan.* events (frequent) ──> rabbitmq ──> equipment-service   (booked dates for the search)
   loan-service <── direct HTTP (rare: new loan, remove item) ──> equipment-service
```
The frontend always calls the same address (`/api/...`); only the gateway knows which service
answers. Each service is a separate project in [`services/`](services/) with its own code,
`Dockerfile`, dependencies, tests and database. Loans change often, so they reach the
equipment-service as events through RabbitMQ; the rare actions on equipment (does an item exist?
may it be removed?) are direct HTTP calls with a timeout.
Details, routing table, events and failure behaviour: [documentation/architecture.md](documentation/architecture.md).
Every request is traced through the gateway, both services and RabbitMQ, and shown in **Jaeger**
(http://localhost:16686/): [documentation/tracing.md](documentation/tracing.md).

![A trace of POST /api/loans in Jaeger](documentation/jaeger-trace.png)

Code review of the design (service boundaries, communication, data ownership, independence):
[documentation/code-review.md](documentation/code-review.md).

**Performance and final quality assessment** (checkpoint 8): [documentation/performance.md](documentation/performance.md).
A Locust load test ([`perf/`](perf/)) measured 10 to 5,000 concurrent users. The system handles **750 users**
(95 % of requests within 1 s, under 1 % failed; about 560 requests/s), up from 300 before two bottlenecks were found
and fixed: SQLite locking in the loan-service, and an overloaded service blocking the other one through a direct call.
It also covers resilience (one service stopped at a time under load), observability (traces) and modularity.
After the submission the system was pushed further (section 6 of the report): with several worker processes per
service and four more fixes it handles **3,000 users** within the same target, up to 5,000 with under 0.1 % failed,
and at most about 5,200 successful requests/s. The limit now is the loan-service's SQLite database (one write at a time).
All charts come from the notebook [`perf/analysis.ipynb`](perf/analysis.ipynb):

```bash
python perf/run_load_test.py        # the measurement: separate Compose project, about 30 min
pip install -r perf/requirements.txt
jupyter nbconvert --to notebook --execute --inplace perf/analysis.ipynb
```

![Throughput and errors vs. load](perf/results/charts/throughput-errors-vs-load.png)

Domain concept map: [documentation/domain-concept-map.md](documentation/domain-concept-map.md)

## Web application
Open **http://localhost:8010/** after starting the app. It is a single page served by the
`frontend` container through the gateway, and talks to the REST API under `/api`:

![Equipment page](documentation/web-ui.png)
![Availability search and 30-day schedule](documentation/web-ui-schedule.png)

- **Equipment** – add, edit, remove and search items; each card shows whether it is free today.
- **Loans** – create, change and cancel loans; an overlapping loan is refused with a clear message in the form.
- **Availability** – search a date range and see a 30-day schedule; loans that clash with the search turn red.

Light theme, keyboard accessible (visible focus, dialogs trap focus and close with Escape), works from
375 px phones to desktop, and respects the "reduce motion" system setting. No external fonts or
libraries, so it also works offline inside the container.

## User stories
- Add, update, remove and view equipment so that the available items are current.
- Create, view, change and cancel loans so that I can manage borrowed equipment.
- Search for equipment available during a date range so that I can find an item to borrow.
- The system prevents overlapping loans so that equipment is not loaned to two people for the same dates.

## Quick start from a fresh checkout

Needs only **Docker Desktop** (with Docker Compose) and **git**. Every command below was run from a
fresh clone and verified.

```bash
git clone https://gitlab.inf.unibz.it/Ali.Hamza/equipment-lending.git
cd equipment-lending

# start (builds the images, creates the data volumes, runs in the background)
docker compose up -d --build
docker compose ps                   # 6 containers; rabbitmq and the two services become "(healthy)"
```

| What | Address |
|---|---|
| **Web application** | **http://localhost:8010/** |
| REST API (through the gateway) | http://localhost:8010/api/equipment, http://localhost:8010/api/loans |
| API docs (Swagger UI, try requests) | http://localhost:8010/api/docs |
| OpenAPI specifications | http://localhost:8010/api/openapi/equipment.json, http://localhost:8010/api/openapi/loans.json |
| RabbitMQ management UI (queues, message rates) | http://localhost:15672/ – user `lending`, password `lending` |
| **Jaeger UI (traces through all services)** | **http://localhost:16686/** – Search → Service `gateway` → Find Traces; or `/trace/<X-Trace-ID of a response>` |

```bash
# stop
docker compose down                 # stops and removes the containers; the data volumes are kept
docker compose up -d                # start again: all equipment and loans are still there
docker compose down -v              # stop AND delete the data volumes (fresh start)

# run all tests - option A: only Docker needed (bash / Git Bash / macOS / Linux)
docker run --rm -v "$PWD":/src -w /src python:3.13-slim sh -c "pip install -q -r requirements-dev.txt && pytest -v"
#   PowerShell: use "${PWD}" instead of "$PWD"

# run all tests - option B: local Python 3.11+
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt      # Windows: .venv\Scripts\pip
.venv/bin/pytest -v                                 # Windows: .venv\Scripts\pytest -v

# one service on its own (only its own dependencies; the other service is stubbed)
cd services/loan-service && pip install -r requirements.txt pytest && pytest
```

Notes
- Port 8010 busy? `API_PORT=9000 docker compose up -d` (PowerShell: `$env:API_PORT=9000` first), then use http://localhost:9000/.
- More capacity: each service runs 2 worker processes; `EQUIPMENT_WORKERS=6 LOAN_WORKERS=12 docker compose up -d` (PowerShell: set `$env:EQUIPMENT_WORKERS` and `$env:LOAN_WORKERS` first) is the split that served the most users in the load test.
- Each service stores its data in its own SQLite file and named volume: `equipment-data`
  (`equipment.db`) and `loan-data` (`loans.db`); RabbitMQ's queues are in `rabbitmq-data`. They survive
  `down`/`up`, restarts and image rebuilds. Only `down -v` deletes them.
- Only the gateway publishes a port for users (plus the RabbitMQ UI on 127.0.0.1); frontend and services
  are reachable only through the gateway.
- Upgrading from checkpoint 5: `docker compose up -d --build --remove-orphans` keeps both databases;
  the tables the services no longer use are simply ignored.
- Logs: `docker compose logs -f` (one service: `docker compose logs -f loan-service`). The gateway's
  access log names the trace of each request (`trace=...`), to open it in Jaeger.
- End-to-end check of the running stack: `bash ci/smoke-test.sh` (Git Bash on Windows).
- Details and how each Docker concept is used: [documentation/docker.md](documentation/docker.md).

**Without Docker (Python 3.11+, for API development only)** – each service on its own port, no gateway
or web page. They find each other on ports 8001/8002 by default; the loan events need a broker:
```bash
pip install -r requirements-dev.txt
docker run -d --name rabbitmq --user rabbitmq -p 5672:5672 -e RABBITMQ_DEFAULT_USER=lending -e RABBITMQ_DEFAULT_PASS=lending rabbitmq:4-alpine
export RABBITMQ_URL=amqp://lending:lending@localhost:5672/%2F   # PowerShell: $env:RABBITMQ_URL="..."
cd services/equipment-service && uvicorn equipment_service.main:app --port 8001   # data/equipment.db
cd services/loan-service && uvicorn loan_service.main:app --port 8002             # data/loans.db (2nd terminal)
```

## Try the commands
```bash
python lending.py --help
python lending.py equipment add --name "Canon EOS R6" --description "Camera"
python lending.py equipment add --name "Tripod" --description "Aluminium"
python lending.py equipment list
python lending.py equipment update 1 --description "Camera + 24-105mm lens"
python lending.py loan create --equipment 1 --from 2027-01-10 --to 2027-01-15 --borrower alice
python lending.py loan create --equipment 1 --from 2027-01-14 --to 2027-01-20   # -> Error 409 (overlap)
python lending.py equipment search --from 2027-01-12 --to 2027-01-13           # -> only the tripod
python lending.py loan change 1 --to 2027-01-12
python lending.py loan list
python lending.py loan cancel 1
python lending.py equipment remove 2
```
The CLI talks to the gateway (`http://localhost:8010/api`), like the web page
(it only needs `pip install -r requirements.txt`).
Point the CLI elsewhere with `LENDING_API_URL=http://host:port/api`.

## REST API
All paths are under `/api` on the gateway (e.g. `GET http://localhost:8010/api/equipment`).

| Method | Path | Purpose |
|---|---|---|
| GET | `/equipment` | list equipment (equipment-service) |
| POST | `/equipment` | add (`name`, `description`) |
| GET / PATCH / DELETE | `/equipment/{id}` | view / update / remove (asks the loan-service: 409 if it has active or upcoming loans, 503 if it cannot be asked) |
| GET | `/equipment/search?from=DATE&to=DATE` | equipment free for the whole range |
| GET | `/loans` | list active loans, `?include_cancelled=true` for all (loan-service) |
| POST | `/loans` | create (`equipment_id`, `date_from`, `date_to`, `borrower`) – asks the equipment-service whether the item exists (404 / 503), 409 on overlap |
| GET / PATCH | `/loans/{id}` | view / change dates or borrower – 409 on overlap |
| POST | `/loans/{id}/cancel` | cancel (kept as history, frees the dates) |

Dates are ISO `YYYY-MM-DD`; ranges are inclusive (a loan ending on the 15th blocks the 15th).
Errors return `{"detail": "..."}`: 404 unknown id, 409 business-rule conflict, 422 invalid input,
503 the other service could not be asked (nothing was changed; try again).

Each service has its own **OpenAPI 3.1 specification** (every endpoint with its parameters,
request/response examples and error responses):
[documentation/openapi-equipment.json](documentation/openapi-equipment.json) and
[documentation/openapi-loans.json](documentation/openapi-loans.json); browse both from
http://localhost:8010/api/docs. Regenerate them after changing the API with
`python tools/export_openapi.py` (a unit test fails if they are out of date). The loan events
exchanged through RabbitMQ are described in
[documentation/asyncapi-loan-events.yaml](documentation/asyncapi-loan-events.yaml) (AsyncAPI 3.0).

Example:
```bash
curl -X POST http://localhost:8010/api/loans -H "Content-Type: application/json" -d '{"equipment_id": 1, "borrower": "alice", "date_from": "2027-01-10", "date_to": "2027-01-15"}'
# 201 {"equipment_id":1,"borrower":"alice","date_from":"2027-01-10","date_to":"2027-01-15","id":1,"status":"active"}
# same dates again -> 409 {"detail":"Equipment 1 is already loaned in that period (loan 1)"}
```

## Tests

CI (GitLab pipelines for build, tests, Docker image, lint and coverage) is described in [documentation/ci.md](documentation/ci.md).

Unit tests cover the key rules: overlapping loans rejected (inclusive dates, adjacent loans allowed),
changing a loan ignores its own range, cancelling frees the dates and locks the loan, equipment with
upcoming loans cannot be removed, input validation (404/422), availability search, data persisting
across restarts, each service identifying itself, the frontend calling only `/api` on the gateway, the
gateway routing every resource, and the OpenAPI files matching the code.

Tests are split like the code:
- `services/equipment-service/tests`, `services/loan-service/tests` – each service **on its own**, the
  other service replaced by a stub: direct calls (404/409, request id passed on), a timeout retried once,
  503 and nothing changed when the other service is down, the rest of the API working without it;
  no loan for an item that is being removed; loan events applied idempotently (duplicates and old
  versions ignored), retried after a temporary error, dead-lettered if invalid; events carrying the
  request id; the outbox keeping events while the broker is down (and marking a batch sent up to a failed event);
  a bulkhead answering 503 at once when too many requests already wait for the other service; the write-ahead log;
  old tables of other services removed.
- `tests/test_system.py` – both services together: each has only its own tables; the events match
  their contract ([documentation/asyncapi-loan-events.yaml](documentation/asyncapi-loan-events.yaml)); the search follows
  loan events; removal is exact even before an event arrived; one service down blocks only the actions
  that need it.
- `tests/test_project.py` – each service has its own Dockerfile and does not import the other's code
  or open its database; the gateway does not expose `/internal`; frontend and OpenAPI files; the load test calls
  only the public API through the gateway, and the performance notebook is committed executed, with its results.
- `tests/test_rabbitmq.py` – both services with a **real RabbitMQ** when `RABBITMQ_URL` is set
  (GitLab and GitHub CI start one as a service container).
Commands to run them: see [Quick start](#quick-start-from-a-fresh-checkout).
