#!/usr/bin/env bash
# End-to-end test of the demo (SPEC section 11): a good backup passes, a truncated one fails with
# exit 1, and the metrics and the alert show it. Starts from a clean stack and leaves it running,
# so it can be inspected afterwards; `docker compose down -v` removes it. Needs Docker and curl.
set -euo pipefail
cd "$(dirname "$0")"

TOKEN="${RESTORECHECK_API_TOKEN:-demo-token-change-me-0123456789}"
RESTORECHECK=http://127.0.0.1:9187
PROMETHEUS=http://127.0.0.1:9090
ALERTMANAGER=http://127.0.0.1:9093
GRAFANA=http://127.0.0.1:3000

step() { printf '\n==> %s\n' "$*"; }
fail() {
  printf '\nFAILED: %s\n' "$*" >&2
  exit 1
}

# wait_for DESCRIPTION SECONDS COMMAND...: retries COMMAND every 3 s until it succeeds.
wait_for() {
  local what="$1" limit="$2"
  shift 2
  local deadline=$((SECONDS + limit))
  until "$@" > /dev/null 2>&1; do
    ((SECONDS < deadline)) || fail "${what} (gave up after ${limit} s)"
    sleep 3
  done
  echo "ok: ${what}"
}

# has_metric NAME VALUE LABEL...: /metrics of serve has a series of NAME with every LABEL and VALUE.
has_metric() {
  local name="$1" value="$2"
  shift 2
  local lines
  lines=$(curl -fsS "${RESTORECHECK}/metrics" | grep "^${name}{") || return 1
  for label in "$@"; do
    lines=$(grep -F "${label}" <<< "${lines}") || return 1
  done
  grep -q " ${value}\$" <<< "${lines}"
}

# prometheus_has QUERY: the instant query returns at least one series.
prometheus_has() {
  curl -fsS --get "${PROMETHEUS}/api/v1/query" --data-urlencode "query=$1" | grep -q '"result":\[{'
}

alertmanager_has() {
  curl -fsS "${ALERTMANAGER}/api/v2/alerts" | grep -q "\"alertname\":\"$1\""
}

trigger() {
  local code
  code=$(curl -sS -o /dev/null -w '%{http_code}' -X POST \
    -H "Authorization: Bearer ${TOKEN}" "${RESTORECHECK}/run/shop")
  # 409: a scheduled run of the target is already queued or running, which serves as well.
  [[ ${code} == 202 || ${code} == 409 ]] || fail "POST /run/shop answered ${code}"
}

# run_once: a one-shot `restorecheck run` in its own container; prints the exit code.
run_once() {
  local code=0
  docker compose run --rm --no-deps restorecheck run --target shop >&2 || code=$?
  echo "${code}"
}

step "Starting the demo from scratch"
docker compose down -v --remove-orphans
docker compose up -d --build --wait --wait-timeout 300

step "A good backup passes"
trigger
wait_for "serve reports shop as passed" 300 \
  has_metric restorecheck_last_run_success 1.0 'target="shop"'
wait_for "Prometheus has scraped the result" 120 \
  prometheus_has 'restorecheck_last_run_success{target="shop"} == 1'
wait_for "Grafana serves the dashboard" 120 \
  curl -fsS "${GRAFANA}/api/dashboards/uid/restorecheck"
if prometheus_has 'ALERTS{alertname="RestoreCheckFailed"}'; then
  fail "RestoreCheckFailed is active for a good backup"
fi
code=$(run_once)
[[ ${code} == 0 ]] || fail "restorecheck run exited ${code} for a good backup, expected 0"
echo "ok: restorecheck run exits 0"

step "A truncated backup fails"
./break-backup.sh
code=$(run_once)
[[ ${code} == 1 ]] || fail "restorecheck run exited ${code} for a truncated backup, expected 1"
echo "ok: restorecheck run exits 1"
trigger
wait_for "serve reports shop as failed" 300 \
  has_metric restorecheck_last_run_status 1.0 'target="shop"' 'status="failed"'
wait_for "Prometheus fires RestoreCheckFailed" 180 \
  prometheus_has 'ALERTS{alertname="RestoreCheckFailed", alertstate="firing", target="shop"}'
wait_for "Alertmanager has RestoreCheckFailed" 120 alertmanager_has RestoreCheckFailed

step "Passed: the demo verifies good backups and catches a broken one"
