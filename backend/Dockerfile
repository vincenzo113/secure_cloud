# syntax=docker/dockerfile:1
# Image "api": FastAPI service, runtime dependencies only (requirements.txt: no scikit-learn, pandas, matplotlib).
# Build context = repository root:
#   docker build -f backend/Dockerfile -t secure-cloud/api:0.1.0 .
# This is the image that receives traffic and is scaled in WP3: few packages, no pip, non-root, read-only code.

# Base image: pin it by digest before the final scan (docker scout recommendations suggests updated tags).
ARG PYTHON_IMAGE=python:3.12-slim-trixie

# ---------- stage 1: build the virtualenv ----------
FROM ${PYTHON_IMAGE} AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
# venv without its own pip: packages are installed by the base image's pip, which never reaches the final stage
RUN python -m venv --without-pip /opt/venv
COPY backend/requirements.txt /tmp/requirements.txt
# wheels only: no compiler needed and no code executed at install time (setup.py)
RUN pip --python /opt/venv/bin/python install --only-binary=:all: -r /tmp/requirements.txt

# ---------- stage 2: runtime ----------
FROM ${PYTHON_IMAGE} AS runtime
LABEL org.opencontainers.image.title="secure-cloud-api" \
      org.opencontainers.image.description="DARWIN Alzheimer classifier - REST API" \
      org.opencontainers.image.version="0.1.0"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH \
    APP_ENV=production \
    HOST=0.0.0.0 \
    PORT=8000 \
    WORKERS=2 \
    RETRAIN_LAUNCHER=none \
    MODEL_STORE_DIR=/models

# pip is not needed at runtime (and is a frequent source of CVEs); unprivileged user with a fixed uid/gid;
# /models is the mount point of the model store (owned by the app user, so a new named volume inherits it)
# security updates of the OS packages: the base image tag lags behind the Debian security archive (openssl,
# glibc: fixable HIGH CVEs in reports/scout/before). Rebuild with --pull --no-cache to pick up new fixes.
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
 && apt-get clean \
 && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/* /var/log/apt /var/log/dpkg.log

RUN python -m pip uninstall -y pip \
 && groupadd --gid 10001 app \
 && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin app \
 && install -d -o 10001 -g 10001 -m 0750 /models

COPY --from=build /opt/venv /opt/venv

# code owned by root: the process can read it but not modify it (the container can run with read_only: true)
WORKDIR /app/backend
COPY backend/alembic.ini ./
COPY backend/migrations ./migrations
COPY backend/scripts ./scripts
COPY backend/app ./app
RUN python -m compileall -q /app/backend

USER 10001:10001
EXPOSE 8000

# /healthz = the process answers (liveness). Compose uses /readyz (databases + model) for its own healthcheck.
HEALTHCHECK --interval=30s --timeout=3s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]

# exec form: Uvicorn is PID 1, receives SIGTERM and shuts down cleanly (resource_status 'down' in log_db)
CMD ["python", "-m", "app"]
