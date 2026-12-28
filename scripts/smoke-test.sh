#!/usr/bin/env bash
#
# smoke-test.sh: black-box checks against a running environment.
#
# Usage: scripts/smoke-test.sh <test|staging|production>
#
# Exit codes: 0 all checks passed, 1 usage error, 3 config missing, 7 a check failed

set -Eeuo pipefail

readonly EXIT_USAGE=1 EXIT_CONFIG=3 EXIT_CHECK_FAILED=7
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
readonly REPO_ROOT

die() { local code="$1"; shift; printf 'ERROR: %s\n' "$*" >&2; exit "${code}"; }

[[ $# -eq 1 ]] || die "${EXIT_USAGE}" "usage: $0 <test|staging|production>"
case "$1" in test|staging|production) ENV_NAME="$1" ;; *) die "${EXIT_USAGE}" "unknown environment '$1'" ;; esac

env_file="${REPO_ROOT}/deploy/env/${ENV_NAME}.env"
key_file="${REPO_ROOT}/secrets/${ENV_NAME}/api_key"
[[ -f "${env_file}" ]] || die "${EXIT_CONFIG}" "missing ${env_file}"
[[ -s "${key_file}" ]] || die "${EXIT_CONFIG}" "missing ${key_file}"

port="$(grep -E '^API_PORT=' "${env_file}" | cut -d= -f2)"
base="http://127.0.0.1:${port}"
key="$(cat "${key_file}")"
failures=0

check() {  # check <description> <expected> <actual>
  if [[ "$2" == "$3" ]]; then
    printf '  ok    %s\n' "$1"
  else
    printf '  FAIL  %s (expected %s, got %s)\n' "$1" "$2" "$3"
    failures=$((failures + 1))
  fi
}
code() { curl --silent --output /dev/null --max-time 5 --write-out '%{http_code}' "$@"; }

echo "smoke test: ${ENV_NAME} (${base})"
frame='{"device_id":"smoke-001","device_name":"smoke","ts":1700000000,"battery":50,"lat":1,"lon":2,"altitude":3}'

check "GET /health is 200"                    200 "$(code "${base}/health")"
check "GET /metrics is 200"                   200 "$(code "${base}/metrics")"
check "POST without key is 401"               401 "$(code -X POST -H 'Content-Type: application/json' -d "${frame}" "${base}/telemetry")"
check "POST with wrong key is 401"            401 "$(code -X POST -H 'X-API-Key: wrong-key-wrong-key-wrong' -H 'Content-Type: application/json' -d "${frame}" "${base}/telemetry")"
check "POST valid frame is 201"               201 "$(code -X POST -H "X-API-Key: ${key}" -H 'Content-Type: application/json' -d "${frame}" "${base}/telemetry")"
check "POST unknown field is 422"             422 "$(code -X POST -H "X-API-Key: ${key}" -H 'Content-Type: application/json' -d '{"device_id":"x","ts":1,"battery":1,"lat":1,"lon":1,"altitude":1,"admin":true}' "${base}/telemetry")"
check "GET device frames is 200"              200 "$(code -H "X-API-Key: ${key}" "${base}/telemetry/smoke-001")"

sqli_rows="$(curl --silent --max-time 5 -H "X-API-Key: ${key}" --get --data-urlencode "name=' OR '1'='1" "${base}/devices/search")"
check "SQL injection probe returns no rows"   "[]" "${sqli_rows}"

headers="$(curl --silent --head --max-time 5 "${base}/health" | tr -d '\r' | tr '[:upper:]' '[:lower:]')"
check "X-Content-Type-Options header"         yes "$(grep -q '^x-content-type-options: nosniff' <<<"${headers}" && echo yes || echo no)"
check "no Server header"                      yes "$(grep -q '^server:' <<<"${headers}" && echo no || echo yes)"

if [[ "${ENV_NAME}" == "production" ]]; then
  check "OpenAPI docs disabled in production" 404 "$(code "${base}/docs")"
fi

if (( failures > 0 )); then
  die "${EXIT_CHECK_FAILED}" "${failures} smoke check(s) failed"
fi
echo "all smoke checks passed"
