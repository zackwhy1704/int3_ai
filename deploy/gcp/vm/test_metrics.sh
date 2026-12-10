#!/usr/bin/env bash
# Monitoring of the backups, M5 ingestion and M6 sign-in (publish-backup-metrics.sh, ops.sh ingest-alert,
# signin-alert), with docker, gcloud and curl replaced by stubs (nothing leaves this PC):
#   - the ingestion worker's age is published in minutes and retention's in hours, from their .ok markers;
#     a missing marker counts as very old
#   - the given-up count comes from the brain container; if the brain cannot answer, that one series is
#     left out and the ages are still published
#   - the metrics timer runs every 10 minutes, so a 1 h worker threshold is checked at least 6 times
#   - ops.sh ingest-alert sets one policy to the 'int3 alerts' email channel: worker > 60 min,
#     retention > 26 h, any given-up message
#   - M6 sign-in: lockouts and held-back codes of the last hour come from the brain container and are
#     published as gauges (left out if the brain is down or answers garbage); ops.sh signin-alert sets one
#     policy (any lockout, any held-back code) to the same email channel, with no log-based metric
# Run from anywhere: bash deploy/gcp/vm/test_metrics.sh
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; GCP="$(cd "$HERE/.." && pwd)"
fail=0; pass=0
ok()  { pass=$((pass+1)); echo "ok   $1"; }
bad() { fail=$((fail+1)); echo "FAIL $1"; }
has() { case "$2" in *"$3"*) ok "$1" ;; *) bad "$1: [$3] not in [$2]" ;; esac; }
hasnt() { case "$2" in *"$3"*) bad "$1: [$3] found" ;; *) ok "$1" ;; esac; }

T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin" "$T/state"
cat > "$T/bin/docker" <<'EOF'
#!/usr/bin/env bash
[ -f "$STUB/docker-fails" ] && exit 1
echo "$*" >> "$STUB/docker.log"
case "$*" in *app.launcher.signin*) cat "$STUB/signin-out" 2>/dev/null || echo "0 0" ;; *) echo 3 ;; esac
EOF
cat > "$T/bin/gcloud" <<'EOF'
#!/usr/bin/env bash
case "$*" in *print-access-token*) echo stub-token ;; *get-value*) echo ops@example.invalid ;; esac
EOF
cat > "$T/bin/curl" <<'EOF'
#!/usr/bin/env bash
method=GET; body=""; url=""
while [ $# -gt 0 ]; do
  case "$1" in -X) method="$2"; shift ;; -d) body="$2"; shift ;; -H) shift ;; -*) ;; *) url="$1" ;; esac; shift
done
printf '%s %s %s\n' "$method" "$url" "$body" >> "$STUB/curl.log"
case "$method $url" in
  "POST "*notificationChannels) echo '{"name":"projects/p/notificationChannels/7","displayName":"int3 alerts"}' ;;
  "GET "*) echo '{}' ;;
  *) echo '{}' ;;
esac
EOF
chmod +x "$T/bin/"*
export STUB="$T" PATH="$T/bin:$PATH" INT3_STATE_DIR="$T/state"

# 1. markers 30 min / 3 h / 2 h / 5 h old
now=$(date +%s)
touch -d "@$((now - 1800))" "$T/state/last-ingest-worker.ok"
touch -d "@$((now - 3*3600 - 60))" "$T/state/last-ingest-expire.ok"
touch -d "@$((now - 2*3600 - 60))" "$T/state/last-backup.ok"
touch -d "@$((now - 5*3600 - 60))" "$T/state/last-restore-test.ok"
out="$(bash "$HERE/publish-backup-metrics.sh")"
sent="$(grep '/timeSeries ' "$T/curl.log" | tail -1)"
has "worker age published in minutes" "$sent" '/int3/ingest_worker_age_minutes"},"resource":{"type":"global","labels":{"project_id":'
has "worker age is 30 min" "$out" "ingest_worker_age_minutes=30 "
has "retention age is 3 h" "$out" "ingest_expire_age_hours=3 "
has "backup ages still published" "$out" "backup_age_hours=2 restore_test_age_hours=5 "
has "given-up count published" "$sent" '/int3/ingest_given_up_24h"}'
has "given-up count from the brain container" "$(cat "$T/docker.log")" "-brain-1 python -m app.ingest.worker --given-up-hours 24"
has "given-up count is 3" "$out" "ingest_given_up_24h=3"
hasnt "no token in the output" "$out" "stub-token"
has "sign-in alarms from the brain container" "$(cat "$T/docker.log")" "-brain-1 python -m app.launcher.signin --alarms-hours 1"
has "sign-in lockouts published" "$sent" '/int3/signin_lockouts_1h"},"resource":{"type":"global"'
has "sign-in breaker published" "$sent" '/int3/signin_breaker_1h"}'
has "sign-in counts 0 0 when quiet" "$out" "signin_lockouts_1h=0 signin_breaker_1h=0"

# 1b. a lockout and two held-back codes in the last hour
echo "1 2" > "$T/signin-out"; : > "$T/curl.log"
out="$(bash "$HERE/publish-backup-metrics.sh")"
sent="$(grep '/timeSeries ' "$T/curl.log" | tail -1)"
has "lockout count is 1" "$out" "signin_lockouts_1h=1 "
has "breaker count is 2" "$out" "signin_breaker_1h=2"
has "lockout value sent" "$sent" '/int3/signin_lockouts_1h"},"resource":{"type":"global","labels":{"project_id":"'
python -c 'import json,sys; d=json.loads(sys.argv[1].split(" ",2)[2]); v={s["metric"]["type"].rsplit("/",1)[1]: s["points"][0]["value"]["int64Value"] for s in d["timeSeries"]}; sys.exit(0 if (v["signin_lockouts_1h"], v["signin_breaker_1h"]) == ("1", "2") else 1)' "$sent" \
  && ok "sent values are 1 and 2" || bad "sent sign-in values"

# 1c. the brain answers garbage (a traceback line): left out, not published as a number
printf 'Traceback (most recent call last):\n' > "$T/signin-out"; : > "$T/curl.log"
out="$(bash "$HERE/publish-backup-metrics.sh")"
sent="$(grep '/timeSeries ' "$T/curl.log" | tail -1)"
hasnt "garbage: no sign-in series" "$sent" "signin_"
has "garbage: reported as unavailable" "$out" "signin_lockouts_1h=unavailable signin_breaker_1h=unavailable"
rm -f "$T/signin-out"

# 2. no markers, brain down: very old, given-up series left out, still published
rm -f "$T/state/"*.ok; : > "$T/curl.log"; touch "$T/docker-fails"
out="$(bash "$HERE/publish-backup-metrics.sh")"; rc=$?
sent="$(grep '/timeSeries ' "$T/curl.log" | tail -1)"
[ "$rc" -eq 0 ] && ok "brain down: the script still succeeds" || bad "brain down: exit $rc"
has "no worker marker counts as very old" "$out" "ingest_worker_age_minutes=9999 "
has "no retention marker counts as very old" "$out" "ingest_expire_age_hours=9999 "
hasnt "brain down: no given-up series" "$sent" "ingest_given_up_24h"
has "brain down: reported as unavailable" "$out" "ingest_given_up_24h=unavailable"
hasnt "brain down: no sign-in series" "$sent" "signin_"
has "brain down: sign-in unavailable" "$out" "signin_lockouts_1h=unavailable signin_breaker_1h=unavailable"
rm -f "$T/docker-fails"

# 3. cadence: every 10 minutes
grep -qx 'OnUnitActiveSec=10min' "$GCP/systemd/int3-backup-metrics.timer" && ok "metrics every 10 minutes" \
  || bad "metrics timer cadence"

# 4. the alert policy
: > "$T/curl.log"
out="$(bash "$GCP/ops.sh" ingest-alert)"
log="$(cat "$T/curl.log")"
policy="$(grep '^POST .*/alertPolicies ' "$T/curl.log")"
has "policy created" "$out" "alert policy 'int3 ingestion stale' is set"
for m in ingest_worker_age_minutes ingest_expire_age_hours ingest_given_up_24h; do
  has "gauge $m declared before the policy" "$log" "\"type\":\"custom.googleapis.com/int3/$m\",\"metricKind\":\"GAUGE\""
done
has "policy notifies the email channel" "$policy" '"notificationChannels":["projects/p/notificationChannels/7"]'
has "channel is email" "$log" '"type":"email","displayName":"int3 alerts"'
has "worker: alert above 60 minutes" "$policy" 'int3/ingest_worker_age_minutes\" AND resource.type=\"global\"","aggregations":[{"alignmentPeriod":"600s","perSeriesAligner":"ALIGN_MAX"}],"comparison":"COMPARISON_GT","thresholdValue":60,'
has "retention: alert above 26 hours" "$policy" 'int3/ingest_expire_age_hours\" AND resource.type=\"global\"","aggregations":[{"alignmentPeriod":"3600s","perSeriesAligner":"ALIGN_MAX"}],"comparison":"COMPARISON_GT","thresholdValue":26,'
has "given up: alert above 0" "$policy" 'int3/ingest_given_up_24h\" AND resource.type=\"global\"","aggregations":[{"alignmentPeriod":"600s","perSeriesAligner":"ALIGN_MAX"}],"comparison":"COMPARISON_GT","thresholdValue":0,'
python -c 'import json,sys; json.loads(sys.argv[1].split(" ",2)[2])' "$policy" && ok "policy body is valid JSON" || bad "policy JSON"

# 5. the M6 sign-in alert policy (gauges, not a log-based metric: the brain's logs stay on the VM)
: > "$T/curl.log"
out="$(bash "$GCP/ops.sh" signin-alert)"
log="$(cat "$T/curl.log")"
policy="$(grep '^POST .*/alertPolicies ' "$T/curl.log")"
has "sign-in policy created" "$out" "alert policy 'int3 sign-in alarm' is set"
for m in signin_lockouts_1h signin_breaker_1h; do
  has "gauge $m declared before the policy" "$log" "\"type\":\"custom.googleapis.com/int3/$m\",\"metricKind\":\"GAUGE\""
done
has "sign-in policy notifies the email channel" "$policy" '"notificationChannels":["projects/p/notificationChannels/7"]'
has "lockout: alert above 0" "$policy" 'int3/signin_lockouts_1h\" AND resource.type=\"global\"","aggregations":[{"alignmentPeriod":"600s","perSeriesAligner":"ALIGN_MAX"}],"comparison":"COMPARISON_GT","thresholdValue":0,'
has "breaker: alert above 0" "$policy" 'int3/signin_breaker_1h\" AND resource.type=\"global\"","aggregations":[{"alignmentPeriod":"600s","perSeriesAligner":"ALIGN_MAX"}],"comparison":"COMPARISON_GT","thresholdValue":0,'
hasnt "no log-based metric is created" "$log" "logging.googleapis.com"
python -c 'import json,sys; json.loads(sys.argv[1].split(" ",2)[2])' "$policy" && ok "sign-in policy body is valid JSON" || bad "sign-in policy JSON"
has "usage lists signin-alert" "$(bash "$GCP/ops.sh" 2>&1)" "ops.sh signin-alert"

echo "== $pass passed, $fail failed"
[ "$fail" -eq 0 ]
