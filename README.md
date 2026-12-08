# Equipment Lending (CI & Delivery – Project 2)

Backend for lending equipment: manage equipment, create/change/cancel loans, search equipment
available in a date range, and reject overlapping loans. REST API (FastAPI), web application and
command-line client; data is stored in SQLite so it survives restarts.

Domain concept map: [documentation/domain-concept-map.md](documentation/domain-concept-map.md)

## Web application
Open **http://localhost:8010/** after starting the app. It is a single page served by the same
container and talks to the REST API:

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
docker compose ps                   # STATUS becomes "(healthy)" after a few seconds
```

| What | Address |
|---|---|
| **Web application** | **http://localhost:8010/** |
| REST API | http://localhost:8010/equipment, http://localhost:8010/loans |
| API docs (Swagger UI, try requests) | http://localhost:8010/docs |
| API docs (ReDoc) | http://localhost:8010/redoc |
| OpenAPI specification | http://localhost:8010/openapi.json (copy in [documentation/openapi.json](documentation/openapi.json)) |

```bash
# stop
docker compose down                 # stops and removes the container; the data volume is kept
docker compose up -d                # start again: all equipment and loans are still there
docker compose down -v              # stop AND delete the data volume (fresh start)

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
- Data is stored in SQLite in the named Docker volume `lending-data` (mounted at `/data`), so it survives
  `down`/`up`, restarts and image rebuilds. Only `down -v` deletes it.
- Logs: `docker compose logs -f api`.
- The CLI is inside the image too: `docker compose exec api python lending.py equipment list`.
- Details and how each Docker concept is used: [documentation/docker.md](documentation/docker.md).

**Without Docker (Python 3.11+)**
```bash
pip install -r requirements.txt     # requirements-dev.txt adds test/lint tools
uvicorn app.main:app --port 8010    # DB file: data/lending.db (override with LENDING_DB)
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
Inside Docker: `docker compose exec api python lending.py equipment list`.
Point the CLI elsewhere with `LENDING_API_URL=http://host:port`.

## REST API
| Method | Path | Purpose |
|---|---|---|
| GET | `/equipment` | list equipment |
| POST | `/equipment` | add (`name`, `description`) |
| GET / PATCH / DELETE | `/equipment/{id}` | view / update / remove (409 if it has active or upcoming loans) |
| GET | `/equipment/search?from=DATE&to=DATE` | equipment free for the whole range |
| GET | `/loans` | list active loans (`?include_cancelled=true` for all) |
| POST | `/loans` | create (`equipment_id`, `date_from`, `date_to`, `borrower`) – 409 on overlap |
| GET / PATCH | `/loans/{id}` | view / change dates or borrower – 409 on overlap |
| POST | `/loans/{id}/cancel` | cancel (kept as history, frees the dates) |

Dates are ISO `YYYY-MM-DD`; ranges are inclusive (a loan ending on the 15th blocks the 15th).
Errors return `{"detail": "..."}`: 404 unknown id, 409 business-rule conflict, 422 invalid input.

The full **OpenAPI 3.1 specification** (every endpoint with its parameters, request/response examples
and error responses) is [documentation/openapi.json](documentation/openapi.json); browse it at
http://localhost:8010/docs. Regenerate it after changing the API with `python tools/export_openapi.py`
(a unit test fails if it is out of date).

Example:
```bash
curl -X POST http://localhost:8010/loans -H "Content-Type: application/json" -d '{"equipment_id": 1, "borrower": "alice", "date_from": "2027-01-10", "date_to": "2027-01-15"}'
# 201 {"equipment_id":1,"borrower":"alice","date_from":"2027-01-10","date_to":"2027-01-15","id":1,"status":"active"}
# same dates again -> 409 {"detail":"Equipment 1 is already loaned in that period (loan 1)"}
```

## Tests

CI (GitLab pipelines for build, tests, Docker image, lint and coverage) is described in [documentation/ci.md](documentation/ci.md).

Unit tests cover the key rules: overlapping loans rejected (inclusive dates, adjacent loans allowed),
changing a loan ignores its own range, cancelling frees the dates and locks the loan, equipment with
upcoming loans cannot be removed, input validation (404/422), availability search, data persisting
across restarts, the web page being served, and the OpenAPI file matching the code.
Commands to run them: see [Quick start](#quick-start-from-a-fresh-checkout).
