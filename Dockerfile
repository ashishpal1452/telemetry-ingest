# syntax=docker/dockerfile:1.7
#
# telemetry-ingest container image: 3-stage build
#
#   base     pinned Python runtime, shared env, unprivileged user
#   builder  resolves dependencies into /opt/venv (hash-checked)
#   runtime  base + venv + app code only: no pip, no compilers, no caches
#
# The base image is pinned by tag AND digest, so a rebuild never pulls a
# silently changed upstream image. Bump it with:
#   docker buildx imagetools inspect python:3.13-slim-trixie
ARG PYTHON_IMAGE=python:3.13-slim-trixie@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f

########################################
# Stage 1: base                        #
########################################
FROM ${PYTHON_IMAGE} AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_INPUT=1

# Fixed UID/GID: predictable volume ownership and Kubernetes runAsUser/runAsGroup.
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home --home-dir /nonexistent \
            --shell /usr/sbin/nologin app

########################################
# Stage 2: builder                     #
########################################
FROM base AS builder

RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH

COPY requirements.txt /tmp/requirements.txt
# The BuildKit cache mount speeds up rebuilds and never lands in an image layer.
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install -r /tmp/requirements.txt \
 && pip uninstall -y pip \
 && find /opt/venv -type d -name '__pycache__' -prune -exec rm -rf {} +

########################################
# Stage 3: runtime                     #
########################################
FROM base AS runtime

LABEL org.opencontainers.image.title="telemetry-ingest" \
      org.opencontainers.image.description="Telemetry ingest API for field devices" \
      org.opencontainers.image.source="https://github.com/OWNER/telemetry-ingest"

ENV PATH=/opt/venv/bin:$PATH \
    APP_ENV=production \
    DB_PATH=/data/telemetry.db

# Shrink the attack surface: nothing installs packages at runtime, so the
# system pip and the parts of the stdlib a server never uses are removed.
RUN python -m pip uninstall -y pip \
 && rm -rf /usr/local/lib/python3.13/ensurepip \
           /usr/local/lib/python3.13/idlelib \
           /usr/local/lib/python3.13/tkinter \
           /usr/local/lib/python3.13/turtledemo \
           /usr/local/lib/python3.13/pydoc_data \
           /usr/local/bin/idle3* /usr/local/bin/pydoc3* \
           /root/.cache /tmp/* /var/lib/apt/lists/* \
 && mkdir -p /data \
 && chown app:app /data \
 && chmod 0750 /data

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
# Code stays owned by root, so the runtime user can read it but not change it.
COPY app/ ./app/

USER 10001:10001
EXPOSE 8000
VOLUME ["/data"]

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).status == 200 else 1)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header", "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1"]
