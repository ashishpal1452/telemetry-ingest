#!/usr/bin/env bash
#
# deploy.sh: deploy, roll back and health-check telemetry-ingest with Docker Compose.
#
# Usage:
#   scripts/deploy.sh <command> <environment> [options]
#
# Commands:
#   init-secrets <env>            Create random secrets in secrets/<env>/ (never overwrites)
#   deploy       <env> [--tag T]  Deploy image tag T (default: local), health-check it and
#                                 roll back automatically if it does not become healthy
#   rollback     <env>            Redeploy the previously deployed tag
#   health       <env>            Check /health of the running environment
#   status       <env>            Show containers and the current/previous tags
#   down         <env>            Stop the environment (data volumes are kept)
#
# Environments: test | staging | production
#
# Options:
#   --tag <tag>        Image tag to deploy (default: local)
#   --build            Build the image locally before deploying
#   --observability    Also start Prometheus, Alertmanager, Grafana, OTel Collector, Jaeger
#   --timeout <sec>    Health-check timeout (default: 60)
#   -h, --help         Show this help
#
# Exit codes:
#   0  success
#   1  usage error (bad command, environment or option)
#   2  missing dependency (docker, docker compose, curl)
#   3  configuration error (env file or secret missing / unsafe)
#   4  deploy failed health check (automatic rollback was attempted)
#   5  rollback impossible or failed
#   6  environment is unhealthy (health command)

set -Eeuo pipefail
IFS=$'\n\t'

readonly EXIT_USAGE=1 EXIT_DEPENDENCY=2 EXIT_CONFIG=3 EXIT_DEPLOY_FAILED=4 \
         EXIT_ROLLBACK_FAILED=5 EXIT_UNHEALTHY=6
readonly VALID_ENVS="test staging production"
readonly TAG_REGEX='^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$'

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
readonly SCRIPT_DIR
readonly REPO_ROOT="${SCRIPT_DIR%/*}"
readonly STATE_DIR="${REPO_ROOT}/.state"

# ------------------------------------------------------------------ helpers --
log()  { printf '%s [%s] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1" "${*:2}" >&2; }
info() { log INFO "$@"; }
warn() { log WARN "$@"; }
die()  { local code="$1"; shift; log ERROR "$@"; exit "${code}"; }

usage() { sed -n '3,/^$/s/^# \{0,1\}//p' "${BASH_SOURCE[0]}"; }

on_error() {
  local exit_code=$? line=$1
  log ERROR "unexpected failure (exit ${exit_code}) at line ${line}: ${BASH_COMMAND}"
}
trap 'on_error ${LINENO}' ERR

require_deps() {
  local dep
  for dep in docker curl; do
    command -v "${dep}" >/dev/null 2>&1 || die "${EXIT_DEPENDENCY}" "'${dep}' is required but not installed"
  done
  docker compose version >/dev/null 2>&1 || die "${EXIT_DEPENDENCY}" "'docker compose' (v2) is required"
  docker info >/dev/null 2>&1 || die "${EXIT_DEPENDENCY}" "cannot reach the Docker daemon: is it running?"
}

validate_env() {
  case "$1" in
    test|staging|production) return 0 ;;
    *) die "${EXIT_USAGE}" "unknown environment '$1' (expected one of: ${VALID_ENVS})" ;;
  esac
}

validate_tag() {
  [[ "$1" =~ ${TAG_REGEX} ]] || die "${EXIT_USAGE}" "invalid image tag '$1' (allowed: ${TAG_REGEX})"
}

env_file()   { printf '%s/deploy/env/%s.env' "${REPO_ROOT}" "$1"; }
secret_dir() { printf '%s/secrets/%s' "${REPO_ROOT}" "$1"; }

check_config() {
  local env="$1" file dir s
  file="$(env_file "${env}")"
  dir="$(secret_dir "${env}")"
  [[ -f "${file}" ]] || die "${EXIT_CONFIG}" "env file not found: ${file}"
  for s in api_key grafana_admin_password; do
    [[ -s "${dir}/${s}" ]] \
      || die "${EXIT_CONFIG}" "secret '${s}' missing for ${env}: run 'scripts/deploy.sh init-secrets ${env}'"
  done
  if [[ "${env}" == "production" ]] && grep -qiE '^(test|change-?me|password)' "${dir}/api_key"; then
    die "${EXIT_CONFIG}" "refusing to deploy production with a placeholder API key"
  fi
}

compose() {
  local env="$1"; shift
  local profile_args=()
  [[ "${WITH_OBSERVABILITY}" == "true" ]] && profile_args=(--profile observability)
  IMAGE_TAG="${CURRENT_TAG:-local}" \
    docker compose --project-directory "${REPO_ROOT}" --env-file "$(env_file "${env}")" \
      ${profile_args[@]+"${profile_args[@]}"} "$@"
}

api_url() {
  local port
  port="$(grep -E '^API_PORT=' "$(env_file "$1")" | cut -d= -f2)"
  [[ "${port}" =~ ^[0-9]+$ ]] || die "${EXIT_CONFIG}" "API_PORT missing or invalid in $(env_file "$1")"
  printf 'http://127.0.0.1:%s' "${port}"
}

wait_healthy() {
  local env="$1" timeout="$2" url deadline
  url="$(api_url "${env}")/health"
  deadline=$(( SECONDS + timeout ))
  info "waiting up to ${timeout}s for ${url}"
  until curl --silent --fail --max-time 3 "${url}" >/dev/null 2>&1; do
    if (( SECONDS >= deadline )); then
      return 1
    fi
    sleep 2
  done
  info "healthy: $(curl --silent --max-time 3 "${url}")"
}

state_get() { [[ -f "${STATE_DIR}/$1.$2" ]] && cat "${STATE_DIR}/$1.$2" || true; }
state_set() { mkdir -p "${STATE_DIR}"; printf '%s\n' "$3" > "${STATE_DIR}/$1.$2"; }

# ----------------------------------------------------------------- commands --
cmd_init_secrets() {
  local env="$1" dir s
  dir="$(secret_dir "${env}")"
  mkdir -p "${dir}"
  chmod 700 "${dir}"  # host side: only the owner can list or read
  for s in api_key grafana_admin_password; do
    if [[ -s "${dir}/${s}" ]]; then
      info "secret '${s}' for ${env} already exists, leaving it untouched"
      continue
    fi
    # 32 random bytes, URL-safe. File is 0644 so the container's UID 10001 can
    # read the bind mount; the 0700 directory keeps other host users out.
    (umask 022; head -c 32 /dev/urandom | base64 | tr -d '\n=+/' > "${dir}/${s}")
    info "created secret '${s}' for ${env}"
  done
}

cmd_deploy() {
  local env="$1" tag="$2" previous
  check_config "${env}"
  previous="$(state_get "${env}" current)"

  if [[ "${BUILD}" == "true" ]]; then
    info "building telemetry-ingest:${tag}"
    docker build --quiet --tag "telemetry-ingest:${tag}" "${REPO_ROOT}" >/dev/null
  fi
  docker image inspect "telemetry-ingest:${tag}" >/dev/null 2>&1 \
    || die "${EXIT_CONFIG}" "image telemetry-ingest:${tag} not found (use --build or load it first)"

  info "deploying telemetry-ingest:${tag} to ${env} (previous: ${previous:-none})"
  CURRENT_TAG="${tag}"
  if [[ "${WITH_OBSERVABILITY}" == "true" ]]; then
    export OTEL_EXPORTER_OTLP_ENDPOINT="http://otel-collector:4318"
  fi
  compose "${env}" up --detach --remove-orphans --no-build --quiet-pull

  if wait_healthy "${env}" "${TIMEOUT}"; then
    [[ -n "${previous}" && "${previous}" != "${tag}" ]] && state_set "${env}" previous "${previous}"
    state_set "${env}" current "${tag}"
    info "deploy of ${tag} to ${env} succeeded"
    return 0
  fi

  warn "deploy of ${tag} to ${env} failed its health check; recent logs:"
  compose "${env}" logs --tail 40 api >&2 || true
  if [[ -n "${previous}" && "${previous}" != "${tag}" ]]; then
    warn "rolling back ${env} to ${previous}"
    CURRENT_TAG="${previous}"
    compose "${env}" up --detach --remove-orphans --no-build --quiet-pull
    wait_healthy "${env}" "${TIMEOUT}" \
      || die "${EXIT_ROLLBACK_FAILED}" "rollback to ${previous} is unhealthy too: manual action needed"
    die "${EXIT_DEPLOY_FAILED}" "deploy failed, ${env} rolled back to ${previous}"
  fi
  die "${EXIT_DEPLOY_FAILED}" "deploy failed and there is no previous version to roll back to"
}

cmd_rollback() {
  local env="$1" previous current
  check_config "${env}"
  previous="$(state_get "${env}" previous)"
  current="$(state_get "${env}" current)"
  [[ -n "${previous}" ]] || die "${EXIT_ROLLBACK_FAILED}" "no previous version recorded for ${env}"
  docker image inspect "telemetry-ingest:${previous}" >/dev/null 2>&1 \
    || die "${EXIT_ROLLBACK_FAILED}" "image telemetry-ingest:${previous} is no longer available"

  info "rolling back ${env}: ${current:-unknown} -> ${previous}"
  CURRENT_TAG="${previous}"
  compose "${env}" up --detach --remove-orphans --no-build --quiet-pull
  wait_healthy "${env}" "${TIMEOUT}" || die "${EXIT_ROLLBACK_FAILED}" "rollback to ${previous} is unhealthy"
  state_set "${env}" current "${previous}"
  [[ -n "${current}" ]] && state_set "${env}" previous "${current}"
  info "rollback complete: ${env} now runs ${previous}"
}

cmd_health() {
  local env="$1"
  wait_healthy "${env}" "${TIMEOUT}" || die "${EXIT_UNHEALTHY}" "${env} is unhealthy"
}

cmd_status() {
  local env="$1"
  info "current=$(state_get "${env}" current) previous=$(state_get "${env}" previous)"
  CURRENT_TAG="$(state_get "${env}" current)"
  compose "${env}" ps
}

cmd_down() {
  local env="$1"
  CURRENT_TAG="$(state_get "${env}" current)"
  WITH_OBSERVABILITY=true  # stop everything that belongs to the project
  compose "${env}" down --remove-orphans
}

# --------------------------------------------------------------------- main --
main() {
  BUILD=false
  WITH_OBSERVABILITY=false
  TIMEOUT=60
  CURRENT_TAG=""
  local tag="local" command="" env=""

  [[ $# -eq 0 ]] && { usage; exit "${EXIT_USAGE}"; }

  while [[ $# -gt 0 ]]; do
    case "$1" in
      -h|--help) usage; exit 0 ;;
      --tag)
        [[ $# -ge 2 ]] || die "${EXIT_USAGE}" "--tag needs a value"
        tag="$2"; shift 2 ;;
      --timeout)
        [[ $# -ge 2 && "$2" =~ ^[0-9]+$ && "$2" -gt 0 ]] \
          || die "${EXIT_USAGE}" "--timeout needs a positive integer (seconds)"
        TIMEOUT="$2"; shift 2 ;;
      --build) BUILD=true; shift ;;
      --observability) WITH_OBSERVABILITY=true; shift ;;
      -*) die "${EXIT_USAGE}" "unknown option '$1' (see --help)" ;;
      *)
        if [[ -z "${command}" ]]; then command="$1"
        elif [[ -z "${env}" ]]; then env="$1"
        else die "${EXIT_USAGE}" "unexpected argument '$1' (see --help)"
        fi
        shift ;;
    esac
  done

  [[ -n "${command}" ]] || die "${EXIT_USAGE}" "missing command (see --help)"
  [[ -n "${env}" ]] || die "${EXIT_USAGE}" "missing environment (one of: ${VALID_ENVS})"
  validate_env "${env}"
  validate_tag "${tag}"

  case "${command}" in
    init-secrets) cmd_init_secrets "${env}" ;;
    deploy)   require_deps; cmd_deploy "${env}" "${tag}" ;;
    rollback) require_deps; cmd_rollback "${env}" ;;
    health)   command -v curl >/dev/null || die "${EXIT_DEPENDENCY}" "'curl' is required"; cmd_health "${env}" ;;
    status)   require_deps; cmd_status "${env}" ;;
    down)     require_deps; cmd_down "${env}" ;;
    *) die "${EXIT_USAGE}" "unknown command '${command}' (see --help)" ;;
  esac
}

main "$@"
