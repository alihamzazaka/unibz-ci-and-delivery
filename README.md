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

## Start the application

**Docker (recommended)** – needs only Docker Desktop, no Python on the host
```bash
docker compose up -d --build        # build the image and start the container in the background
docker compose ps                   # STATUS should become "(healthy)"
docker compose logs -f api          # follow the logs (Ctrl+C to stop following)
docker compose down                 # stop and remove the container (data is kept)
docker compose down -v              # ... and also delete the data volume
```
- API on http://localhost:8010, interactive docs on http://localhost:8010/docs.
- Another host port? `API_PORT=9000 docker compose up -d` (PowerShell: `$env:API_PORT=9000` first).
- Data lives in the named volume `lending-data`, so it survives `down`/`up` and image rebuilds.
- The CLI is inside the image too: `docker compose exec api python lending.py equipment list`.
- Details and how each Docker concept is used: [documentation/docker.md](documentation/docker.md).

**Locally (Python 3.11+)**
```bash
pip install -r requirements.txt     # requirements-dev.txt adds test/lint tools
uvicorn app.main:app --reload       # DB file: data/lending.db (override with LENDING_DB)
```

API documentation (generated, try requests in the browser): http://localhost:8010/docs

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
Errors: 404 unknown id, 409 business-rule conflict, 422 invalid input.

## Tests

CI (GitLab pipelines for build, tests, Docker image, lint and coverage) is described in [documentation/ci.md](documentation/ci.md).

```bash
pip install -r requirements-dev.txt
pytest -q
```
