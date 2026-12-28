# telemetry-ingest

A small FastAPI service that receives telemetry frames from field devices, validates them and stores them in SQLite. This repository makes it **safe to build, ship and run automatically, on every commit**. Each commit goes through a hardened container image, security-gated CI/CD, separate environments with a manual production gate, observability (metrics, traces, alerts, SLOs) and an ops toolkit.

| | |
|---|---|
| Runtime | Python 3.15 on Chainguard distroless (CI also tests on 3.13) · FastAPI · SQLite |
| Image | 3-stage build, **36 MB** compressed, non-root (65532), read-only rootfs, no shell/pip, **0 HIGH/CRITICAL CVEs** at pin time |
| CI | GitHub Actions: lint · test · secret scan · SAST · dependency scan · build · image scan · DAST → staging → **manual approval** → production |
| Observability | `/health`, `/metrics`, OpenTelemetry traces, Prometheus + 5 alerts (with promtool tests), Grafana dashboard, Alertmanager |

**Contents:** [Quick start](#quick-start) · [Run locally](#run-everything-locally) · [CI/CD](#cicd-pipeline) · [Secrets and rotation](#secret-handling) · [Container](#container-image) · [Observability](#observability) · [Threat model](#threat-model) · [Findings triage](#findings-triage) · [Next steps](#next-steps) · [Runbook](docs/RUNBOOK.md)

---

## Quick start

Requirements: Docker (with Compose v2), bash and curl. No cloud account is needed.

```bash
scripts/deploy.sh init-secrets test                 # random secrets in ./secrets/test (git-ignored)
scripts/deploy.sh deploy test --build --observability
scripts/smoke-test.sh test

curl -s localhost:18001/health
curl -s -X POST localhost:18001/telemetry \
  -H "X-API-Key: $(cat secrets/test/api_key)" -H 'Content-Type: application/json' \
  -d '{"device_id":"uav-001","device_name":"alpha","ts":1700000000,"battery":87.5,"lat":17.38,"lon":78.48,"altitude":120}'
```

Open Grafana at <http://localhost:18201> (user `admin`, password in `secrets/test/grafana_admin_password`), Prometheus at <http://localhost:18101> and Jaeger at <http://localhost:18301>.

## Run everything locally

### Unit, API and security tests

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install --require-hashes -r requirements-dev.txt
pytest --cov                 # 52 tests, coverage gate 85% (currently ~96%)
ruff check . && ruff format --check .
```

### Environments: test, staging, production

There is one `docker-compose.yml` and one **non-secret** env file per environment in `deploy/env/`. Each environment is its own Compose project (`telemetry-<env>`), so it gets its own containers, network, volumes, ports and secrets. All three can run side by side:

| | test | staging | production |
|---|---|---|---|
| API port | 18001 | 18002 | 18003 |
| Log level | DEBUG | INFO | INFO |
| Rate limit / min / client | off (lets DAST run) | 1200 | 600 |
| Trace sampling | 100% | 100% | 10% |
| OpenAPI docs | on | on | **off** |

```bash
scripts/deploy.sh init-secrets staging
scripts/deploy.sh deploy staging --build      # health-checked; rolls back automatically on failure
scripts/deploy.sh rollback staging            # back to the previous tag
scripts/deploy.sh status staging
scripts/deploy.sh down staging                # keeps data volumes
```

`deploy.sh` runs in strict mode (`set -Eeuo pipefail`). It validates every argument (command, environment, tag format, timeout), checks its dependencies, prints clear errors and returns documented exit codes: `0` ok · `1` usage · `2` missing dependency · `3` config/secret missing · `4` deploy failed and was rolled back · `5` rollback failed · `6` unhealthy. Run `scripts/deploy.sh --help` for details.

### Running the security scanners locally

```bash
docker run --rm -v "$PWD:/repo" zricethezav/gitleaks:v8.30.1 git /repo --config /repo/.gitleaks.toml
docker run --rm -v "$PWD:/src" -w /src semgrep/semgrep:1.190.0 semgrep scan --config .semgrep/rules.yml --config p/owasp-top-ten --config p/python --error --severity ERROR app
pip install bandit pip-audit && bandit -r app -c pyproject.toml -lll && pip-audit --strict -r requirements.txt
docker build -t telemetry-ingest:local . && trivy image --severity HIGH,CRITICAL --exit-code 1 telemetry-ingest:local
docker run --rm -i hadolint/hadolint:v2.18.0 < Dockerfile
```

---

## CI/CD pipeline

File: [`.github/workflows/ci.yml`](.github/workflows/ci.yml). It runs on every push and pull request.

```
 lint ─────────────────────────────┐
 test (py3.13, py3.15) ────────────┤
 secret-scan (gitleaks) ───────────┤
 sast (semgrep + bandit) ──────────┤
 dependency-scan (pip-audit) ──────┼──> deploy-staging ──> deploy-production
 build ──┬─> image-scan (trivy) ───┤     (main only)       (manual approval)
         └─> dast (ZAP + smoke) ───┘
```

| Stage | What runs | Fails on |
|-------|-----------|----------|
| lint | ruff (incl. flake8-bandit `S` rules), hadolint, shellcheck, actionlint, promtool config + **alert rule unit tests**, `compose config` for every env | any error / hadolint warning |
| test | pytest on Python 3.13 and 3.15, coverage ≥ 85%, JUnit + coverage artifacts | any failure |
| secret-scan | gitleaks over **the whole git history** | any leak |
| sast | Semgrep (project rules in `.semgrep/rules.yml` + `p/owasp-top-ten`, `p/python`, `p/secrets`, `p/dockerfile`), Bandit; SARIF uploaded to code scanning | ERROR / HIGH |
| dependency-scan | pip-audit on the hash-locked runtime and dev requirements | **any** known vulnerability |
| build | Buildx with GitHub Actions layer cache; checks a size budget (< 200 MB), a non-root user and a HEALTHCHECK | build error, contract broken |
| image-scan | Trivy vuln + secret scan of the image, Trivy config scan of Dockerfile and compose, CycloneDX SBOM artifact | HIGH / CRITICAL |
| dast | deploys the image to the `test` env with `deploy.sh`, runs the smoke test, then an **authenticated OWASP ZAP API scan** driven by the OpenAPI spec | FAIL-level rules (SQLi, XSS, RCE, path traversal, error disclosure…) |
| deploy-staging | `main` only, after **every** gate is green: loads the same image artifact, injects secrets, health-checked deploy, smoke test | unhealthy / smoke failure |
| deploy-production | same image, waits for **manual approval** (GitHub environment `production` with required reviewers) | unhealthy / smoke failure |

Supply-chain and speed choices:

- **Pinning.** Every third-party action is pinned to a full commit SHA and every container image to a digest. Python dependencies are locked with sha256 hashes (`--require-hashes`). Dependabot opens update PRs for all four ecosystems, and those PRs go through the same gates.
- **Least privilege.** The workflow token is `contents: read` by default. Only the SAST job gets `security-events: write`. Checkouts use `persist-credentials: false`. The `github.actor` value reaches scripts through `env`, never through template interpolation.
- **Speed.** Independent jobs run in parallel, pip and Docker layer caches are used, the ZAP image is pre-pulled in the background and the ZAP scan is time-boxed. A full run reaches staging in about 4 minutes.

### One-time GitHub setup

1. **Settings → Environments → New environment** `staging` (no protection needed).
2. **New environment** `production` → enable **Required reviewers** and add yourself. This is the manual approval gate.
3. Optional: add the environment secrets `STAGING_API_KEY` and `PRODUCTION_API_KEY`. Without them the pipeline generates throwaway random keys for the simulated deploys.
4. Optional (public repos): enable code scanning so the Semgrep SARIF shows up under Security → Code scanning.

### Pipeline runs (deliverable)

The history is ordered so the gates can be seen working:

| Run | Commit | Result |
|-----|--------|--------|
| [Failing run](https://github.com/ashishpal1452/telemetry-ingest/actions/runs/52342746912) | `ci: add GitHub Actions pipeline with security gates`: the pipeline runs against the original application code | ❌ Semgrep + ruff (SQL injection, MD5), pip-audit (17 vulnerabilities in 3 packages), Trivy (53 HIGH OS CVEs + 4 HIGH/CRITICAL in Python packages), smoke test (SQL injection probe leaks rows). Deploys skipped. |
| [Passing run](https://github.com/ashishpal1452/telemetry-ingest/actions/runs/52343121474) | after the `fix(security)`, `build(deps)` and `build:` commits | ✅ every gate green, staging deployed, production deployed after manual approval |

---

## Secret handling

**What was wrong:** a live API key (`tk_live_…`) was hard-coded as the default in `app/main.py` and in `docker-compose.yml`, and it was present in every commit of the history. Anyone with read access to the repo, a clone, a fork, a CI log or the image could send and read telemetry.

**What changed:**

| Layer | Now |
|-------|-----|
| Code | No defaults. The key is read from `API_KEY_FILE` (secret mount) or `API_KEY`. The service **refuses to start** without one or with one under 24 characters, and compares keys in constant time. |
| Repo | `secrets/`, `.env*` are git-ignored. gitleaks scans every commit in CI. Semgrep blocks `os.getenv("…KEY…", "<default>")`. |
| History | Rewritten with `git filter-repo --replace-text`. The literal key is replaced with `REMOVED_SECRET` in every commit (`gitleaks git` over the full history reports 0 leaks). |
| Image | `.dockerignore` is an allow-list (`app/`, `requirements.txt` only), so `.git`, `secrets/` and `.env` can never enter the build context. Trivy secret-scans the built image. |
| Runtime | Docker Compose `secrets:` mount `./secrets/<env>/api_key` at `/run/secrets/api_key`. The key never appears in `docker inspect` env vars. In CI it comes from GitHub environment secrets. In Kubernetes it would be a Secret volume, ideally synced from Vault or a cloud secret manager by External Secrets. |

### Rotating credentials

The service accepts **several keys at once** (one per line in the secret file), so a rotation needs no downtime. Applied to the leaked `tk_live_…` key:

1. **Assume compromise.** The key sat in git history, so treat it as public. Open an incident and record the exposure window (first commit → rotation).
2. **Generate** a new key: `head -c 32 /dev/urandom | base64 | tr -d '\n=+/'`.
3. **Overlap:** write *both* keys to the secret (new key on line 1, old on line 2), then run `scripts/deploy.sh deploy <env>`. Old and new devices both keep working.
4. **Roll out** the new key to the device fleet through its provisioning channel.
5. **Watch** `telemetry_auth_failures_total` and the `TelemetryIngestAuthFailureSpike` alert. Once traffic with the old key is gone, **remove the old key** and redeploy. From then on the old key gets a 401.
6. **Clean up the leak:** history is already rewritten. Force-push, ask every collaborator to re-clone, delete forks and caches you control, and ask GitHub Support to purge cached views and PR refs. Rewriting history does **not** make a leaked key safe again. Only revoking it does.
7. **Audit:** review access logs and stored data for misuse during the exposure window (unknown device IDs, reads of other devices' data).
8. **Same procedure** for the Grafana password and for future CI secrets. Rotate on a schedule (for example every 90 days) and immediately whenever someone with access leaves.

---

## Container image

[`Dockerfile`](Dockerfile) has three stages:

1. **builder** (Chainguard `python` -dev): `pip install --require-hashes --no-deps --only-binary=:all:` from the lock into `/opt/venv`, then pip is removed from the venv.
2. **assemble**: adds `app/`, precompiles bytecode (fast cold start on a read-only rootfs) and creates `/data` owned by UID 65532.
3. **runtime** (Chainguard `python`, distroless Wolfi): copies only the venv, the code and `/data`. It has **no shell, no package manager and no pip**. It runs as **65532:65532**, code is root-owned (read-only to the app), and it has a `HEALTHCHECK` on `/health`.

Both base images are pinned **by digest only** (no `latest`, no mutable tag).

**Why Chainguard instead of `python:3.13-slim`:** the hardened slim build was 46 MB, but Trivy reported **53 HIGH/CRITICAL CVEs** in Debian packages (util-linux, sqlite, ncurses, login, dpkg…) with **no fixed version**. Google distroless (Debian-based) still had 51. Wolfi packages are rebuilt continuously, so the Chainguard runtime has 0 findings and is smaller (36 MB). The trade-offs: Python is 3.15, which CI tests explicitly, and debugging uses an ephemeral debug container ([runbook](docs/RUNBOOK.md#debugging-a-distroless-container)).

At runtime, Compose adds `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges`, CPU/memory/PID limits, a small `tmpfs` for `/tmp`, and ports bound to `127.0.0.1`.

## Application hardening

| Concern (OWASP API Top 10) | Control |
|---|---|
| API1/API3 object & property level | Strict pydantic model: `extra="forbid"` (no mass assignment of `id`/`checksum`), every field bounded, NaN/Infinity rejected, `device_id` restricted to `[A-Za-z0-9_.:-]{1,64}` |
| API2 broken authentication | No default key; constant-time comparison over all valid keys; failures counted and alerted |
| API4 resource consumption | 64 KiB body limit (Content-Length and streamed bytes), per-client token-bucket rate limit, `limit` bounded 1..100 (the original `min(limit, 100)` allowed `limit=-1`, which SQLite treats as *no limit*), container CPU/memory/PID limits |
| API8 misconfiguration | Security headers (CSP `default-src 'none'`, `nosniff`, `DENY`, HSTS, no `Server`), OpenAPI/docs disabled in production, 422/500 responses never echo input or internals |
| Injection | All SQL is parameterized and LIKE wildcards are escaped |
| Integrity | SHA-256 frame checksum (was MD5) |

---

## Observability

- **`/health`**: liveness and readiness. It runs `SELECT 1` against the database and returns 503 when degraded. It is used by the Docker HEALTHCHECK, `deploy.sh` and the smoke tests.
- **`/metrics`**: RED metrics labelled by **route template** (`/telemetry/{device_id}`, not raw paths), so label cardinality cannot be blown up by scanners. It also exposes business and security counters (`telemetry_frames_ingested_total`, `telemetry_auth_failures_total`) and build info.
- **Tracing**: OpenTelemetry SDK with FastAPI auto-instrumentation and OTLP/HTTP export to an OTel Collector, which forwards to Jaeger. It is configured only through standard `OTEL_*` variables and is completely off (SDK not loaded) when no endpoint is set. JSON logs carry `trace_id`/`span_id` so logs and traces can be correlated.
- **Prometheus** ([`observability/prometheus`](observability/prometheus)): scrape config, recording rules for the SLIs, and alerts:

| Alert | Condition | Severity |
|---|---|---|
| `TelemetryIngestDown` | `up == 0` for 1m | critical |
| `TelemetryIngestHighErrorRate` | 5xx ratio > 5% for 5m | critical |
| `TelemetryIngestErrorBudgetBurn` | 1h **and** 5m error ratio > 14.4 × (1 − 99.5%) | critical |
| `TelemetryIngestHighLatency` | p95 > 500 ms for 10m | warning |
| `TelemetryIngestAuthFailureSpike` | > 1 bad key / s for 5m | warning (security) |

  The rules have **promtool unit tests** (`alerts.test.yml`), which run in CI. Each alert links to its [runbook](docs/RUNBOOK.md) section.
- **Alertmanager** routes by severity and team and suppresses error-rate and latency pages while the service is down. **Grafana** is provisioned with Prometheus and Jaeger data sources and a service-overview dashboard.

---

## Threat model

**Assets:** telemetry data (device locations: sensitive, potentially safety-relevant), the device API key(s), the integrity of the stored data (operations decisions rely on it), and the build/deploy pipeline, which can push code to production.

**Actors:** internet scanners and bots; an attacker holding a leaked or extracted device key (devices sit in the field and can be captured and torn down); a malicious or compromised dependency or base image; a contributor or compromised account pushing to the repo; a curious insider with repo or CI access.

| # | Risk | Impact | Mitigations | Residual |
|---|------|--------|-------------|----------|
| 1 | **Shared device key leaks** (repo history, a device teardown, logs) | Forged telemetry, reads of every device's location history | Key removed from code and history; runtime-mounted secrets; multi-key rotation; auth-failure alert; gitleaks on every commit | **High.** One shared key for the whole fleet: one captured device compromises all. → per-device credentials (mTLS) in next steps |
| 2 | **Injection / input abuse** (SQLi in search, malformed frames) | Data exfiltration or destruction, poisoned data | Parameterized SQL, strict schema, Semgrep custom rules, security tests, authenticated ZAP DAST | Low |
| 3 | **Availability (DoS)** from floods, large bodies or expensive searches | Lost telemetry | Body limit, rate limit, bounded `limit`, resource limits, down/error/latency alerts, auto-rollback | Medium: the rate limit is per process, `LIKE '%x%'` scans the table, and SQLite allows a single writer |
| 4 | **Supply chain**: a malicious package or a vulnerable base image | Code execution inside the service or in CI | Hash-locked deps, pip-audit, Trivy, digest-pinned images, SHA-pinned actions, distroless runtime, Dependabot, SBOM | Medium: no signature or provenance verification yet |
| 5 | **CI/CD compromise**: a malicious PR or a stolen token deploys code | Arbitrary code in production | Read-only default token, no secrets on PR jobs, production behind required reviewers, the same tested image promoted, no `pull_request_target` | Medium: images are not signed, branch protection must be enabled on the repo |
| 6 | **Container escape / lateral movement** after an app compromise | Host takeover | Non-root, read-only rootfs, no shell/pip, all capabilities dropped, no-new-privileges, ports on localhost only | Low |
| 7 | **Information disclosure** through docs, errors, metrics or logs | Reconnaissance, data leak | Docs off in production, generic error bodies, no input echo, keys never logged | Low: `/metrics` is unauthenticated (accepted, see triage) |
| 8 | **Data in transit/at rest** is plaintext | Location data exposed on the wire or on disk | TLS is expected at the ingress (HSTS already set) | Medium: TLS termination and encryption at rest are not yet part of this repo |

---

## Findings triage

Every scanner finding raised against the starting code and during hardening, and what was done about it.

| # | Finding | Found by | Severity | Decision | Justification |
|---|---------|----------|----------|----------|---------------|
| 1 | SQL injection in `search_by_name` (string concatenation into `LIKE`) | Semgrep `sqlite-query-built-from-strings`, ruff S608, Bandit B608, smoke test | Critical | **Fixed** | Bound parameter, escaped LIKE wildcards, 9 regression tests |
| 2 | Live API key hard-coded in `main.py` default and `docker-compose.yml`, present in all history | Code review; Semgrep `hardcoded-default-secret` now guards it; gitleaks guards history | Critical | **Fixed** | Removed, history rewritten, runtime secrets, rotation procedure above. **The key must still be revoked.** |
| 3 | API key compared with `!=` (timing side channel) | Semgrep `non-constant-time-secret-compare` | Medium | **Fixed** | `hmac.compare_digest` over all valid keys |
| 4 | MD5 used for frame checksum | Bandit B324, Semgrep `weak-hash-for-integrity`, ruff S324 | High | **Fixed** | SHA-256 over canonical JSON |
| 5 | `random.uniform` in `retry_delay` | Bandit B311, ruff S311 | Low | **Accepted risk** | Retry jitter is not security-relevant; inline `# nosec B311` with a justification comment |
| 6 | starlette 0.27.0: PYSEC-2026-1943, -1941, -161, -2280, -2281, -248, -249 | pip-audit | High | **Fixed** | Upgraded to fastapi 0.169.1 / starlette 1.11.2 |
| 7 | anyio 3.7.1: PYSEC-2026-4024 | pip-audit | Medium | **Fixed** | Upgraded to anyio 4.16.0 |
| 8 | 53 HIGH/CRITICAL OS CVEs in Debian `python:3.13-slim-trixie` (util-linux ×40, libsqlite3 ×6, ncurses, libc, systemd, dpkg…), all **without a fix** | Trivy image | High | **Fixed** | Runtime moved to Chainguard distroless: 0 findings. Not suppressed, because 53 unfixable CVEs in a ~90-package OS is attack surface we do not need |
| 9 | Original Dockerfile: `python:latest`, runs as root, no HEALTHCHECK, pip cache kept, `COPY . .` (pulled `.git` into the image) | Trivy config DS-0002 (HIGH), DS-0001, DS-0026; hadolint DL3007, DL3042; review | High | **Fixed** | 3-stage, digest-pinned, non-root, HEALTHCHECK, allow-list `.dockerignore` |
| 10 | `USER root` in builder/assemble stages | hadolint DL3002 | Warning | **False positive** | Those stages are discarded. Only the runtime stage (USER 65532) ships; inline `hadolint ignore` with a comment |
| 11 | `limit=-1` returned all rows (`min(-1, 100)` → SQLite `LIMIT -1`) | Code review, security tests | Medium | **Fixed** | `Query(ge=1, le=100)` |
| 12 | No input bounds (lat/lon/battery/NaN, unknown fields, unbounded strings) | Code review, ZAP fuzzing | Medium | **Fixed** | Strict pydantic model, 422 without echoing input |
| 13 | SQLite connections never closed (`with sqlite3.connect()` only commits) | Code review | Medium (DoS via fd exhaustion) | **Fixed** | Context manager that commits/rolls back and closes |
| 14 | Swagger UI / OpenAPI exposed | Code review | Low | **Fixed** | Disabled when `APP_ENV=production` (kept in test, where ZAP uses the spec) |
| 15 | Ports published on `0.0.0.0` in compose | Review | Medium | **Fixed** | Bound to `127.0.0.1`; an ingress/TLS proxy is the intended entry point |
| 16 | `/metrics` and `/health` unauthenticated | Review, ZAP (informational) | Low | **Accepted risk** | They expose no data, only counters with bounded labels. Prometheus scrapes on the private network. In production, restrict at the ingress/NetworkPolicy |
| 17 | OWASP ZAP authenticated API scan (120 rules, ~4 000 requests) | ZAP 2.17.1 | n/a | **No findings** | 0 FAIL, 0 WARN, and no 5xx produced by fuzzing |
| 18 | gitleaks on full rewritten history | gitleaks 8.30.1 | n/a | **No findings** | The placeholder `REMOVED_SECRET` is allow-listed in `.gitleaks.toml` |

Current suppression files: `.trivyignore.yaml` (empty), `.zap/rules.tsv` (only promotes rules to FAIL, ignores nothing), `.gitleaks.toml` (one placeholder), and two inline suppressions (#5, #10).

---

## Next steps

With another week, in priority order:

1. **Per-device identity.** Replace the shared key with per-device credentials (mTLS client certificates from a small CA, or per-device keys stored hashed with a device registry), so a captured device can be revoked alone. Then add authorization so a device can only read its own frames (API1 BOLA).
2. **Sign and attest images.** Push to a registry (GHCR), sign with cosign keyless (OIDC), attach the SBOM and SLSA build provenance, and verify signatures at deploy time (admission policy with Kyverno or Sigstore policy-controller).
3. **Kubernetes on kind.** Helm chart with `runAsNonRoot`, `readOnlyRootFilesystem`, seccomp `RuntimeDefault`, NetworkPolicies (only the ingress reaches the API, only Prometheus reaches `/metrics`), External Secrets, PodDisruptionBudget, HPA. Progressive delivery (Argo Rollouts canary gated on the SLO burn rate).
4. **Postgres instead of SQLite.** Concurrent writers, `pg_trgm` index for the name search, encryption at rest, backups with restore tests, migrations (Alembic).
5. **Edge protection.** TLS termination, a distributed rate limit and a WAF at the ingress/gateway. Request IDs, and access logs shipped to Loki.
6. **Stronger testing.** Schemathesis property-based API fuzzing, mutation testing on the validators, k6 load test in CI with latency SLO assertions, nightly full (non-time-boxed) ZAP scan.
7. **Pipeline hardening.** Branch protection with required checks and signed commits, OpenSSF Scorecard, `zizmor` for workflow security, `harden-runner` egress policy, and Renovate auto-merge for digest-only bumps that pass all gates.
8. **Ops maturity.** SLO dashboard with error-budget policy, synthetic probes (blackbox exporter), real Alertmanager receivers (PagerDuty/Slack via file-mounted credentials), and an incident postmortem template.

---

## Repository layout

```
app/                  FastAPI service (config, security middleware, observability, db)
tests/                unit, API, config, observability and OWASP-oriented security tests
Dockerfile            3-stage, distroless, non-root
docker-compose.yml    api + observability profile, one compose project per env
deploy/env/           non-secret per-environment configuration
scripts/deploy.sh     deploy / rollback / health / status / init-secrets
scripts/smoke-test.sh black-box checks against a running environment
observability/        prometheus (scrape, recording rules, alerts + tests), alertmanager,
                      grafana (datasources, dashboard), otel-collector
.github/workflows/    CI/CD pipeline; dependabot.yml
.semgrep/ .zap/ .gitleaks.toml .trivyignore.yaml   scanner configuration and suppressions
docs/RUNBOOK.md       on-call runbook (one section per alert)
SECURITY.md           security policy and gate summary
```
