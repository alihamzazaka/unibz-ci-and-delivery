# Checkpoint 2 – Dockerizing the application

## Files
| File | Purpose |
|---|---|
| `Dockerfile` | Recipe for the **image**: multi-stage build on Chainguard's minimal Python images (no known vulnerabilities): build stage installs dependencies, distroless runtime stage holds only Python, the venv and the app |
| `.dockerignore` | Keeps `.git`, tests, docs and local data out of the build context |
| `docker-compose.yml` | Starts the API **container** with its port mapping and data **volume** |

## Run it
```bash
docker compose up -d --build
docker compose ps                       # wait for "(healthy)"
curl http://localhost:8010/health       # {"status":"ok"}
docker compose exec api python lending.py equipment add --name Drill --description "18V"
docker compose exec api python lending.py equipment list
docker compose down                     # data stays in the volume
docker compose up -d                    # ... and is still there
```

## How the Docker concepts from docs.docker.com/get-started are applied
| Concept | Where in this project |
|---|---|
| **Container** | `equipment-lending-api-1`, an isolated process running uvicorn + the API |
| **Image** | `equipment-lending:latest`, built from the `Dockerfile` (~240 MB) |
| **Registry** | Base images `cgr.dev/chainguard/python` are pulled from Chainguard's registry; ours could be pushed to the GitLab container registry |
| **Docker Compose** | `docker-compose.yml` describes the whole app; one command starts it |
| **Image layers / build cache** | `requirements.txt` is copied and installed *before* the code, so editing code does not reinstall dependencies |
| **Building / tagging** | `docker compose build` builds; `image: equipment-lending:latest` tags it |
| **Publishing ports** | `ports: "${API_PORT:-8010}:8000"` maps host port 8010 to container port 8000 |
| **Overriding defaults** | `LENDING_DB` env var and `API_PORT` can be changed without editing files |
| **Persisting data (volumes)** | SQLite file at `/data/lending.db` in the named volume `lending-data` |
| **Multi-container apps** | One service today; Compose makes adding e.g. a PostgreSQL service a few lines |

## Good practices used
- Slim base image, `--no-cache-dir`, `.dockerignore` → smaller image, faster builds.
- Runs as non-root uid 1000, not root; the runtime image has no shell or package manager.
- `HEALTHCHECK` on `/health`, so `docker compose ps` shows whether the API really works.
- `restart: unless-stopped` brings the API back after a crash or Docker restart.
- `PYTHONUNBUFFERED=1` so logs appear immediately in `docker compose logs`.

## Verified
- Image builds; container reports `(healthy)`; process runs as uid 1000.
- Creating an overlapping loan through the CLI inside the container returns 409.
- After `docker compose down` and `up` the loan is still there (volume works).

Note: if an old `lending-data` volume was created by an earlier root-user image, run
`docker compose down -v` once so the volume is recreated with the right owner.
