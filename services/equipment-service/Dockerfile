# equipment-service image - built from this folder only:  docker build -t equipment-service services/equipment-service
#
# Multi-stage build on Chainguard's minimal Python images (rebuilt daily, near zero
# known vulnerabilities): the build stage installs the dependencies into a venv, the
# distroless runtime stage has only Python, the venv and this service's code.

# ---------- build stage ----------
FROM cgr.dev/chainguard/python:latest-dev AS build
USER root
WORKDIR /srv
COPY requirements.txt .
RUN python -m venv /venv \
    && /venv/bin/pip install --no-cache-dir --upgrade pip \
    && /venv/bin/pip install --no-cache-dir -r requirements.txt
# data directory owned by the unprivileged runtime user (uid 1000)
RUN mkdir /data && chown 1000:1000 /data

# ---------- runtime stage ----------
FROM cgr.dev/chainguard/python:latest
# the only other service it calls directly (rarely: when an item is removed)
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LENDING_DATA_DIR=/data \
    LOAN_SERVICE_URL=http://loan-service:8000 \
    PATH="/venv/bin:$PATH"
WORKDIR /srv
COPY --from=build /venv /venv
COPY --from=build --chown=1000:1000 /data /data
COPY equipment_service ./equipment_service
USER 1000
# this service's own SQLite database lives here; mount a volume to keep it
VOLUME /data
EXPOSE 8000
# exec form: the runtime image has no shell
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"]
ENTRYPOINT ["python", "-m", "uvicorn", "equipment_service.main:app"]
CMD ["--host", "0.0.0.0", "--port", "8000"]
