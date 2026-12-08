# Equipment Lending API + CLI
FROM python:3.13-slim

# no .pyc files, logs appear immediately in `docker logs`
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LENDING_DB=/data/lending.db

WORKDIR /srv

# dependencies first: this layer is cached until requirements.txt changes
COPY requirements.txt .
# patch OS packages and pip itself, then install runtime dependencies only
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY lending.py .

# run as an unprivileged user that owns the data directory
RUN useradd --create-home appuser && mkdir /data && chown appuser /data
USER appuser

# the SQLite file lives here; mount a volume to keep it across containers
VOLUME /data
EXPOSE 8000

HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
