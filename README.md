# Equipment Lending (CI & Delivery – Project 2)

Backend for lending equipment: manage equipment, create/change/cancel loans, search equipment
available in a date range, and reject overlapping loans. Web application, REST API (FastAPI) and
command-line client; data is stored in SQLite so it survives restarts.

## Architecture (microservices)
```
browser / CLI ──> gateway (nginx, :8010) ──┬──> frontend           (web page)
                                           ├──> equipment-service  /api/equipment…  ── equipment.db
                                           └──> loan-service       /api/loans…      ── loans.db
              equipment-service <── events ──> rabbitmq <── events ──> loan-service
```
The frontend always calls the same address (`/api/...`); only the gateway knows which service
answers. Each service has its own database; what it needs from the other service (equipment
names, booked dates) it keeps as a local copy, updated by events through RabbitMQ.
Details, routing table, events and guarantees: [documentation/architecture.md](documentation/architecture.md).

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

# start (builds the image, creates the data volume, runs in the background)
docker compose up -d --build
docker compose ps                   # 5 containers; rabbitmq and the two services become "(healthy)"
```

| What | Address |
|---|---|
| **Web application** | **http://localhost:8010/** |
| REST API (through the gateway) | http://localhost:8010/api/equipment, http://localhost:8010/api/loans |
| API docs (Swagger UI, try requests) | http://localhost:8010/api/docs |
| OpenAPI specifications | http://localhost:8010/api/openapi/equipment.json, http://localhost:8010/api/openapi/loans.json |
| RabbitMQ management UI (queues, message rates) | http://localhost:15672/ – user `lending`, password `lending` |

```bash
# stop
docker compose down                 # stops and removes the containers; the data volumes are kept
docker compose up -d                # start again: all equipment and loans are still there
docker compose down -v              # stop AND delete the data volumes (fresh start)

# run the unit tests - option A: only Docker needed (bash / Git Bash / macOS / Linux)
docker run --rm -v "$PWD":/src -w /src python:3.13-slim sh -c "pip install -q -r requirements-dev.txt && pytest -v"
#   PowerShell: use "${PWD}" instead of "$PWD"

# run the unit tests - option B: local Python 3.11+
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt      # Windows: .venv\Scripts\pip
.venv/bin/pytest -v                                 # Windows: .venv\Scripts\pytest -v
```

Notes
- Port 8010 busy? `API_PORT=9000 docker compose up -d` (PowerShell: `$env:API_PORT=9000` first), then use http://localhost:9000/.
- Each service stores its data in its own SQLite file and named volume: `equipment-data`
  (`equipment.db`) and `loan-data` (`loans.db`); RabbitMQ's queues are in `rabbitmq-data`. They survive
  `down`/`up`, restarts and image rebuilds. Only `down -v` deletes them.
- Only the gateway publishes a port for users (plus the RabbitMQ UI on 127.0.0.1); frontend and services
  are reachable only through the gateway.
- **Upgrading from the shared-database version** (volume `lending-data`, before the message queue): copy
  the old data into the new databases once, then start as usual. The old volume is only read.
  ```bash
  docker compose run --rm --no-deps -v equipment-lending_lending-data:/legacy:ro --entrypoint python equipment-service -m app.migrate equipment /legacy/lending.db
  docker compose run --rm --no-deps -v equipment-lending_lending-data:/legacy:ro --entrypoint python loan-service -m app.migrate loans /legacy/lending.db
  docker compose up -d --remove-orphans
  ```
  (Git Bash: put `MSYS_NO_PATHCONV=1` before each command.)
- Logs: `docker compose logs -f` (one service: `docker compose logs -f loan-service`).
- The CLI is inside the backend image too: `docker compose exec loan-service python lending.py equipment list`.
- End-to-end check of the running stack: `bash ci/smoke-test.sh` (Git Bash on Windows).
- Details and how each Docker concept is used: [documentation/docker.md](documentation/docker.md).

**Without Docker (Python 3.11+, for API development only)** – each service on its own port, no gateway
or web page. The services need a message broker to see each other's changes:
```bash
pip install -r requirements.txt
docker run -d --name rabbitmq --user rabbitmq -p 5672:5672 -e RABBITMQ_DEFAULT_USER=lending -e RABBITMQ_DEFAULT_PASS=lending rabbitmq:4-alpine
export RABBITMQ_URL=amqp://lending:lending@localhost:5672/%2F   # PowerShell: $env:RABBITMQ_URL="..."
uvicorn app.equipment_service:app --port 8001     # http://localhost:8001/equipment  (data/equipment.db)
uvicorn app.loan_service:app --port 8002          # http://localhost:8002/loans      (data/loans.db)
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
The CLI talks to the gateway (`http://localhost:8010/api`), like the web page.
Inside Docker: `docker compose exec loan-service python lending.py equipment list`.
Point the CLI elsewhere with `LENDING_API_URL=http://host:port/api`.

## REST API
All paths are under `/api` on the gateway (e.g. `GET http://localhost:8010/api/equipment`).

| Method | Path | Purpose |
|---|---|---|
| GET | `/equipment` | list equipment (equipment-service) |
| POST | `/equipment` | add (`name`, `description`) |
| GET / PATCH / DELETE | `/equipment/{id}` | view / update / remove (409 if it has active or upcoming loans) |
| GET | `/equipment/search?from=DATE&to=DATE` | equipment free for the whole range |
| GET | `/loans` | list active loans, `?include_cancelled=true` for all (loan-service); each loan includes `equipment_name` from the loan-service's copy |
| POST | `/loans` | create (`equipment_id`, `date_from`, `date_to`, `borrower`) – 409 on overlap |
| GET / PATCH | `/loans/{id}` | view / change dates or borrower – 409 on overlap |
| POST | `/loans/{id}/cancel` | cancel (kept as history, frees the dates) |

Dates are ISO `YYYY-MM-DD`; ranges are inclusive (a loan ending on the 15th blocks the 15th).
Errors return `{"detail": "..."}`: 404 unknown id, 409 business-rule conflict, 422 invalid input.

Each service has its own **OpenAPI 3.1 specification** (every endpoint with its parameters,
request/response examples and error responses):
[documentation/openapi-equipment.json](documentation/openapi-equipment.json) and
[documentation/openapi-loans.json](documentation/openapi-loans.json); browse both from
http://localhost:8010/api/docs. Regenerate them after changing the API with
`python tools/export_openapi.py` (a unit test fails if they are out of date).

Example:
```bash
curl -X POST http://localhost:8010/api/loans -H "Content-Type: application/json" -d '{"equipment_id": 1, "borrower": "alice", "date_from": "2027-01-10", "date_to": "2027-01-15"}'
# 201 {"equipment_id":1,"borrower":"alice","date_from":"2027-01-10","date_to":"2027-01-15","id":1,"status":"active","equipment_name":"Canon EOS R6"}
# same dates again -> 409 {"detail":"Equipment 1 is already loaned in that period (loan 1)"}
```

## Tests

CI (GitLab pipelines for build, tests, Docker image, lint and coverage) is described in [documentation/ci.md](documentation/ci.md).

Unit tests cover the key rules: overlapping loans rejected (inclusive dates, adjacent loans allowed),
changing a loan ignores its own range, cancelling frees the dates and locks the loan, equipment with
upcoming loans cannot be removed, input validation (404/422), availability search, data persisting
across restarts, each service identifying itself, the frontend calling only `/api` on the gateway, the
gateway routing every resource, and the OpenAPI files matching the code.

Microservice and messaging tests: each service has its own database; the loan-service only knows an
item after `equipment.created` reached it and follows renames; the equipment-service's search and
removal check follow `loan.*` events; removing an item removes its loans in both services; duplicate
and out-of-date events are ignored; the outbox keeps events while the broker is down and the API keeps
working; the migration from the shared database. In unit tests an in-memory broker moves the events;
`tests/test_messaging.py::test_events_flow_through_rabbitmq` runs both services against a **real
RabbitMQ** when `RABBITMQ_URL` is set (GitLab and GitHub CI start one as a service container).
Commands to run them: see [Quick start](#quick-start-from-a-fresh-checkout).
