#!/usr/bin/env bash
case "$(head -c 65536 "${BASH_SOURCE[0]:-$0}" 2>/dev/null)" in *$'\r'*) echo "refused: ${BASH_SOURCE[0]:-$0} has Windows (CRLF) line endings; check it out again with LF (.gitattributes)" >&2; exit 2;; esac #
# Every 10 minutes (int3-backup-metrics.timer): publish how long ago the last GOOD backup, restore test,
# ingestion worker run and ingestion retention run were, as Cloud Monitoring gauges, and how many forwarded
# messages the worker gave up on in the last 24 h, and the M6 sign-in alarm counts of the last hour. The alerts
# (ops.sh backup-alert, ingest-alert, signin-alert) fire on
# age, so every failure mode is covered the same way: a failing script, a timer that never ran, a full disk. (A stopped VM publishes nothing; the uptime
# check covers that.) No marker yet counts as very old on purpose. Numbers only; no secrets.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
STATE="${INT3_STATE_DIR:-/var/lib/int3}"   # overridable for test_metrics.sh only
age() { [ -f "$1" ] && echo $(( ( $(date +%s) - $(stat -c %Y "$1") ) / ${2:-3600} )) || echo 9999; }  # <file> [unit s]
now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
series() {  # <metric> <value>
  printf '{"metric":{"type":"custom.googleapis.com/int3/%s"},"resource":{"type":"global","labels":{"project_id":"%s"}},"points":[{"interval":{"endTime":"%s"},"value":{"int64Value":"%s"}}]}' \
    "$1" "$GCP_PROJECT" "$now" "$2"
}
backup=$(age "$STATE/last-backup.ok"); restore=$(age "$STATE/last-restore-test.ok")
worker=$(age "$STATE/last-ingest-worker.ok" 60); expire=$(age "$STATE/last-ingest-expire.ok")
all="$(series backup_age_hours "$backup"),$(series restore_test_age_hours "$restore")"
all="$all,$(series ingest_worker_age_minutes "$worker"),$(series ingest_expire_age_hours "$expire")"
# Messages given up after INGEST_MAX_ATTEMPTS (a count from the audit, no content). If the brain is down this
# is skipped; the worker's age then grows and alerts on its own.
given_up=$(docker exec "$DEPLOY_PROJECT-brain-1" python -m app.ingest.worker --given-up-hours 24 2>/dev/null) || given_up=""
case "$given_up" in ''|*[!0-9]*) given_up="" ;; *) all="$all,$(series ingest_given_up_24h "$given_up")" ;; esac
# M6 sign-in alarms over the last hour, counts from the sign-in audit (no email or code): emails locked after
# repeated dead codes, and codes held back (circuit breaker open or the sender queue full). Skipped if the
# brain cannot answer (then the uptime check or the other series show the outage).
signin=$(docker exec "$DEPLOY_PROJECT-brain-1" python -m app.launcher.signin --alarms-hours 1 2>/dev/null) || signin=""
lockouts="${signin%% *}"; breaker="${signin##* }"
case "$signin" in
  [0-9]*' '[0-9]*) case "$lockouts$breaker" in *[!0-9]*) signin="" ;; esac ;;
  *) signin="" ;;
esac
if [ -n "$signin" ]; then
  all="$all,$(series signin_lockouts_1h "$lockouts"),$(series signin_breaker_1h "$breaker")"
else
  lockouts=unavailable; breaker=unavailable
fi
curl -fsS -X POST "https://monitoring.googleapis.com/v3/projects/$GCP_PROJECT/timeSeries" \
  -H "Authorization: Bearer $(gcloud auth print-access-token)" -H 'content-type: application/json' \
  -d "{\"timeSeries\":[$all]}" >/dev/null
echo "[metrics] backup_age_hours=$backup restore_test_age_hours=$restore ingest_worker_age_minutes=$worker" \
     "ingest_expire_age_hours=$expire ingest_given_up_24h=${given_up:-unavailable}" \
     "signin_lockouts_1h=$lockouts signin_breaker_1h=$breaker"
