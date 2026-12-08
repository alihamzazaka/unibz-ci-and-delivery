# Equipment Lending backend image (used by both equipment-service and loan-service) + CLI
#
# Multi-stage build on Chainguard's minimal Python images, which are rebuilt
# daily and carry (near) zero known vulnerabilities:
#   build   - has pip and a shell; installs the dependencies into a venv
#   runtime - distroless: only Python and the venv, no shell or package manager

# ---------- build stage ----------
FROM cgr.dev/chainguard/python:latest-dev AS build

USER root
WORKDIR /srv

# dependencies first: this layer is cached until requirements.txt changes
COPY requirements.txt .
RUN python -m venv /venv \
    && /venv/bin/pip install --no-cache-dir --upgrade pip \
    && /venv/bin/pip install --no-cache-dir -r requirements.txt

# data directory owned by the unprivileged runtime user (uid 1000)
RUN mkdir /data && chown 1000:1000 /data

# ---------- runtime stage ----------
FROM cgr.dev/chainguard/python:latest

# no .pyc files, logs appear immediately in `docker logs`;
# the CLI inside the container goes through the gateway, like every other client
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LENDING_DATA_DIR=/data \
    LENDING_API_URL=http://gateway:8080/api \
    PATH="/venv/bin:$PATH"

WORKDIR /srv

COPY --from=build /venv /venv
COPY --from=build --chown=1000:1000 /data /data
COPY app ./app
COPY lending.py .

# run as an unprivileged user that owns the data directory
USER 1000

# the service's own SQLite file (equipment.db or loans.db) lives here; mount a volume to keep it
VOLUME /data
EXPOSE 8000

# exec form: the runtime image has no shell
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"]

# docker-compose.yml chooses the service: app.equipment_service:app or app.loan_service:app
ENTRYPOINT ["python", "-m", "uvicorn"]
CMD ["app.equipment_service:app", "--host", "0.0.0.0", "--port", "8000"]
