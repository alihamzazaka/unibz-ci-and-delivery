# Checkpoint 2 – Dockerizing the application

> **Since checkpoint 5** the app runs as five containers (gateway, frontend, equipment-service,
> loan-service, rabbitmq), each service with its own database volume; **since checkpoint 6** each
> service also has its own folder and `Dockerfile`; **since checkpoint 7** a sixth container, `jaeger`,
> collects the traces ([tracing.md](tracing.md)). See [architecture.md](architecture.md). The
> concepts below still apply; the commands are updated.

## Files
| File | Purpose |
|---|---|
| `services/equipment-service/Dockerfile`, `services/loan-service/Dockerfile` | One recipe per service **image**: multi-stage build on Chainguard's minimal Python images (no known vulnerabilities): build stage installs that service's dependencies, distroless runtime stage holds only Python, the venv and that service's package |
| `services/*/.dockerignore` | Keep tests, caches and local data out of each service's build context |
| `docker-compose.yml` | Starts the gateway, frontend, two service and RabbitMQ **containers**, the port mapping and the data **volumes** |
| `frontend/Dockerfile`, `gateway/Dockerfile` | nginx images for the web page and the API gateway (the gateway uses `nginxinc/nginx-unprivileged:1.31-alpine-otel`: non-root, with nginx's OpenTelemetry module for tracing) |

## Run it
```bash
docker compose up -d --build
docker compose ps                       # wait for "(healthy)"
curl http://localhost:8010/health       # {"status": "ok", "service": "gateway"}
python lending.py equipment add --name Drill --description "18V"   # CLI on the host, through the gateway
python lending.py equipment list
docker build -t loan-service services/loan-service                  # one service's image on its own
docker compose down                     # data stays in the volume
docker compose up -d                    # ... and is still there
```

## How the Docker concepts from docs.docker.com/get-started are applied
| Concept | Where in this project |
|---|---|
| **Container** | `gateway`, `frontend`, `equipment-service`, `loan-service`, `rabbitmq`, `jaeger` – isolated processes |
| **Image** | `equipment-lending-equipment-service`, `equipment-lending-loan-service` (one per service), `equipment-lending-frontend`, `equipment-lending-gateway`; `rabbitmq:4-management-alpine` and `jaegertracing/jaeger:2.23.0` from Docker Hub |
| **Registry** | Base images `cgr.dev/chainguard/python` are pulled from Chainguard's registry; ours could be pushed to the GitLab container registry |
| **Docker Compose** | `docker-compose.yml` describes the whole app; one command starts it |
| **Image layers / build cache** | `requirements.txt` is copied and installed *before* the code, so editing code does not reinstall dependencies |
| **Building / tagging** | `docker compose build` builds; `image: equipment-lending-loan-service:latest` etc. tags them |
| **Publishing ports** | only the gateway: `ports: "${API_PORT:-8010}:8080"` maps host port 8010 to the gateway |
| **Overriding defaults** | `API_PORT`, `RABBITMQ_UI_PORT`, `JAEGER_UI_PORT`, `RABBITMQ_USER`/`RABBITMQ_PASSWORD` and `LENDING_DATA_DIR` can be changed without editing files |
| **Persisting data (volumes)** | `equipment-data` (`/data/equipment.db`), `loan-data` (`/data/loans.db`) and `rabbitmq-data` (durable queues) |
| **Multi-container apps** | Five services on one Compose network, reaching each other by service name (`http://loan-service:8000`); a YAML anchor (`x-backend`) shares the RabbitMQ settings of the two backend services |

## Good practices used
- Slim base image, `--no-cache-dir`, `.dockerignore` → smaller image, faster builds.
- Every container runs as a non-root user; the service images have no shell or package manager.
- `HEALTHCHECK` on `/health`, so `docker compose ps` shows whether the API really works.
- `restart: unless-stopped` brings the API back after a crash or Docker restart.
- `PYTHONUNBUFFERED=1` so logs appear immediately in `docker compose logs`.

## Verified
- Images build; containers report `(healthy)`; processes run as uid 1000; each service image
  contains only its own package.
- Creating an overlapping loan returns 409.
- After `docker compose down` and `up` the loan is still there (volume works).
