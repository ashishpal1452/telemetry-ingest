# syntax=docker/dockerfile:1.7
#
# telemetry-ingest container image: 3-stage build
#
#   1. builder   Chainguard python -dev image: resolves hash-locked deps into /opt/venv
#   2. assemble  adds the app, precompiles bytecode, prepares the data dir
#   3. runtime   Chainguard python (distroless, Wolfi): no shell, no package
#                manager, no pip, non-root by default, 0 known CVEs at pin time
#
# Why Chainguard instead of python:*-slim: the Debian slim base carried ~50
# HIGH/CRITICAL CVEs with no fixed version available (util-linux, sqlite,
# ncurses, login...). Wolfi packages are rebuilt daily, so a digest bump picks
# up fixes instead of waiting on a distro point release. See README "Triage".
#
# Both images are pinned by digest only (no mutable tag). The two digests must
# be bumped together so the Python minor version matches; Dependabot does it.
#   docker buildx imagetools inspect cgr.dev/chainguard/python:latest-dev
#   docker buildx imagetools inspect cgr.dev/chainguard/python:latest
ARG BUILDER_IMAGE=cgr.dev/chainguard/python@sha256:5e91a3834913ff4e251b9ed79c1a9bb80e8bfb85c1a931a7f6955c49bdbb704b
ARG RUNTIME_IMAGE=cgr.dev/chainguard/python@sha256:5e04c143c732c2d329d4602ecda2a8939ec5f4928109e55e4f468fb45ec3fa5b

########################################
# Stage 1: builder (dependencies)      #
########################################
FROM ${BUILDER_IMAGE} AS builder

# Build stages need root to write /opt and chown /data. They are discarded:
# only stage 3, which runs as 65532, is shipped.
# hadolint ignore=DL3002
USER root
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_INPUT=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH

COPY requirements.txt /tmp/requirements.txt
# --require-hashes: every wheel must match the sha256 in the lock file.
# --no-deps: the lock is complete; nothing unpinned can sneak in.
# The BuildKit cache mount speeds up rebuilds and never lands in a layer.
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --require-hashes --no-deps --only-binary=:all: -r /tmp/requirements.txt \
 && pip uninstall -y pip

########################################
# Stage 2: assemble (app + bytecode)   #
########################################
FROM ${BUILDER_IMAGE} AS assemble

# hadolint ignore=DL3002
USER root
COPY --from=builder /opt/venv /opt/venv
COPY app/ /app/app/

# Precompile bytecode: the runtime filesystem is read-only, so without this
# every cold start would re-parse all modules. Then prepare the data dir that
# the unprivileged runtime user (65532) owns.
RUN python -m compileall -q -j 0 --invalidation-mode unchecked-hash /opt/venv /app \
 && mkdir -p /data \
 && chown 65532:65532 /data \
 && chmod 0750 /data

########################################
# Stage 3: runtime                     #
########################################
FROM ${RUNTIME_IMAGE} AS runtime

LABEL org.opencontainers.image.title="telemetry-ingest" \
      org.opencontainers.image.description="Telemetry ingest API for field devices" \
      org.opencontainers.image.source="https://github.com/ashishpal1452/telemetry-ingest"

ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    APP_ENV=production \
    DB_PATH=/data/telemetry.db

# Code and dependencies are owned by root: the runtime user can read, not modify.
COPY --from=assemble /opt/venv /opt/venv
COPY --from=assemble /app /app
COPY --from=assemble --chown=65532:65532 /data /data

WORKDIR /app
# 65532 = "nonroot" in Chainguard/distroless images. Numeric, so Kubernetes
# runAsNonRoot can verify it.
USER 65532:65532
EXPOSE 8000
VOLUME ["/data"]

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD ["/opt/venv/bin/python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).status == 200 else 1)"]

ENTRYPOINT ["/opt/venv/bin/python", "-m", "uvicorn", "app.main:app"]
CMD ["--host", "0.0.0.0", "--port", "8000", "--no-server-header", "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1"]
