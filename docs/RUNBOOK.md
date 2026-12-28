# telemetry-ingest runbook

Operational guide for on-call. Every Prometheus alert links to a section here.

## Service at a glance

| Item | Value |
|------|-------|
| What it does | Receives JSON telemetry frames from field devices (`POST /telemetry`), stores them in SQLite, serves reads (`GET /telemetry/{device_id}`) and a name search for the ops dashboard |
| Auth | Shared device API key in the `X-API-Key` header; several keys can be valid at once (rotation) |
| SLO | 99.5% of API requests return a non-5xx response over 30 days (error budget: 0.5%, ~3.6 h/month) |
| Latency objective | p95 under 500 ms |
| Health | `GET /health`: 200 `{"status":"ok"}`, 503 when the database is unreachable |
| Metrics | `GET /metrics` (Prometheus): `http_requests_total`, `http_request_duration_seconds`, `http_requests_in_flight`, `telemetry_frames_ingested_total`, `telemetry_auth_failures_total`, `telemetry_ingest_info` |
| Traces | OpenTelemetry → Collector → Jaeger (when started with `--observability`) |
| Logs | JSON lines on stdout carrying `trace_id`/`span_id`: `docker compose --env-file deploy/env/<env>.env logs -f api` |

Local URLs per environment (all bound to 127.0.0.1):

| | test | staging | production |
|---|---|---|---|
| API | :18001 | :18002 | :18003 |
| Prometheus | :18101 | :18102 | :18103 |
| Grafana | :18201 | :18202 | :18203 |
| Jaeger | :18301 | :18302 | :18303 |
| Alertmanager | :18401 | :18402 | :18403 |

The Grafana `admin` password is in `secrets/<env>/grafana_admin_password`.

## First five minutes (any alert)

```bash
scripts/deploy.sh status  <env>      # containers, current and previous tag
scripts/deploy.sh health  <env>      # /health with retries
docker compose --env-file deploy/env/<env>.env logs --tail 200 api
```

Then open the Grafana dashboard "telemetry-ingest: service overview" and check
whether the problem began at a deploy (compare with `.state/<env>.current`).
**If it started with a deploy, roll back first and investigate after:**

```bash
scripts/deploy.sh rollback <env>
```

---

## TelemetryIngestDown

**Meaning:** Prometheus could not scrape `api:8000/metrics` for 1 minute. Devices cannot deliver data.

1. `scripts/deploy.sh status <env>`. Is the container running, restarting or unhealthy?
2. Restarting: read `logs --tail 200 api`.
   - `ConfigError: No API key configured` / `API_KEY_FILE points to a missing file`: the secret mount is missing. Check `secrets/<env>/api_key` exists and is not empty, then redeploy.
   - `API key is too short`: someone put a placeholder in the secret. Replace it (see README "Rotating credentials").
   - `sqlite3.OperationalError: unable to open database file`: the volume is missing or has the wrong owner. It must be writable by UID 65532.
3. Container healthy but the alert still fires: the problem is between Prometheus and the API (network, wrong target). Check the Prometheus Targets page.
4. A deploy just happened: `scripts/deploy.sh rollback <env>`.

## TelemetryIngestHighErrorRate

**Meaning:** more than 5% of requests return 5xx, sustained for 5 minutes.

1. Dashboard panel "Responses by status": which route is failing?
2. Logs: search for `"level": "ERROR"`. Every unhandled error is logged as `unhandled error: <ExceptionType>` together with its `trace_id`.
3. Open that trace in Jaeger to see the failing span.
4. `database is locked` errors under load: SQLite's write concurrency is the limit, see README "Next steps" (Postgres). Short-term fix: scale traffic down or roll back.
5. If it began with a deploy: roll back.

## TelemetryIngestErrorBudgetBurn

**Meaning:** both the 1h and the 5m error ratios exceed 14.4× the SLO rate (7.2%). At this rate 2% of the monthly error budget burns every hour, and the whole budget in about 2 days.

Treat it like HighErrorRate but with more urgency. After recovery, record the budget spent in the incident ticket. If the budget is exhausted, freeze feature deploys until it recovers.

## TelemetryIngestHighLatency

**Meaning:** p95 latency has been above 500 ms for 10 minutes.

1. Dashboard: is it one route or all of them? Does it line up with a traffic increase ("Request rate by route")?
2. `http_requests_in_flight` climbing means the API is saturated. Check the container CPU/memory limit: `docker stats`.
3. `/devices/search` is slow when the table is large because a `LIKE '%term%'` cannot use an index. See "Next steps" (FTS / Postgres trigram index).
4. Jaeger: sort traces by duration and look at the slowest spans.

## TelemetryIngestAuthFailureSpike

**Meaning:** more than 1 rejected API key per second for 5 minutes. Severity warning, routed to security.

Likely causes, most common first:
1. **A rotation just happened** and part of the fleet still uses the old key. Check the rotation ticket. If needed, add the old key back to `secrets/<env>/api_key` temporarily (one key per line) and redeploy.
2. **Credential stuffing / scanning.** Check access logs for client IPs. The per-client rate limiter returns 429 after `RATE_LIMIT_PER_MINUTE`. Block persistent sources at the edge.
3. **A key has leaked** (seen in a repo, a paste site or a device teardown): follow README "Rotating credentials" right away.

---

## Routine operations

| Task | Command |
|------|---------|
| Deploy a tag | `scripts/deploy.sh deploy <env> --tag <tag>` (auto-rollback on failed health check, exit code 4) |
| Build and deploy local code | `scripts/deploy.sh deploy <env> --build` |
| Roll back | `scripts/deploy.sh rollback <env>` |
| Start with observability | add `--observability` |
| Smoke test | `scripts/smoke-test.sh <env>` |
| Stop (keeps data) | `scripts/deploy.sh down <env>` |
| Back up the DB | `docker compose --env-file deploy/env/<env>.env cp api:/data/telemetry.db ./backup-$(date +%F).db` |

### Debugging a distroless container

The runtime image has no shell, by design. Use an ephemeral debug container
that shares the target's namespaces instead of adding tools to the image:

```bash
docker debug telemetry-<env>-api-1          # Docker Desktop
# or
docker run --rm -it --pid=container:telemetry-<env>-api-1 \
  --network=container:telemetry-<env>-api-1 busybox sh
```

## Script exit codes

`deploy.sh`: 0 ok · 1 usage · 2 missing dependency · 3 config/secret missing · 4 deploy failed (rolled back) · 5 rollback failed · 6 unhealthy
`smoke-test.sh`: 0 ok · 1 usage · 3 config missing · 7 a check failed
