#!/usr/bin/env bash
# The VM's systemd timers are complete and wired the same way everywhere (deploy/gcp/systemd):
#   - every timer has its service, and every service's ExecStart script exists in deploy/gcp/vm
#   - startup.sh (first boot) and update.sh (each deploy) enable exactly the same timers: all of them
#   - the M5 ingestion timers: the worker every 10 minutes, the retention daily
#   - the ingestion scripts run inside the brain container with its own roles: no admin secret is loaded
# Run from anywhere: bash deploy/gcp/vm/test_timers.sh
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; SD="$(cd "$HERE/../systemd" && pwd)"
fail=0; pass=0
ok()  { pass=$((pass+1)); echo "ok   $1"; }
bad() { fail=$((fail+1)); echo "FAIL $1"; }

timers=$(cd "$SD" && ls *.timer | sort | tr '\n' ' ')
for t in $timers; do
  svc="${t%.timer}.service"
  [ -f "$SD/$svc" ] && ok "$t has $svc" || bad "$t has no $svc"
  script=$(sed -n 's#^ExecStart=/bin/bash /opt/int3/deploy/gcp/vm/##p' "$SD/$svc" 2>/dev/null)
  [ -n "$script" ] && [ -f "$HERE/$script" ] && ok "$svc runs vm/$script, which exists" || bad "$svc ExecStart script missing: $script"
done

enabled() { grep -o 'systemctl enable --now [^#]*' "$1" | tr ' ' '\n' | grep '\.timer$' | sort | tr '\n' ' '; }
[ "$(enabled "$HERE/startup.sh")" = "$timers" ] && ok "startup.sh enables every timer" \
  || bad "startup.sh enables [$(enabled "$HERE/startup.sh")], want [$timers]"
[ "$(enabled "$HERE/update.sh")" = "$timers" ] && ok "update.sh enables every timer" \
  || bad "update.sh enables [$(enabled "$HERE/update.sh")], want [$timers]"

grep -qx 'OnCalendar=\*:0/10' "$SD/int3-ingest-worker.timer" && ok "ingest worker: every 10 minutes" || bad "ingest worker schedule"
grep -qE '^OnCalendar=\*-\*-\* [0-9]{2}:[0-9]{2}:00 UTC$' "$SD/int3-ingest-expire.timer" && ok "ingest retention: daily" || bad "ingest retention schedule"
grep -qx 'Persistent=true' "$SD/int3-ingest-expire.timer" && ok "ingest retention catches up after downtime" || bad "retention not Persistent"

for s in ingest-worker.sh ingest-expire.sh; do
  grep -q 'docker exec "$DEPLOY_PROJECT-brain-1" python -m app\.' "$HERE/$s" && ok "$s runs in the brain container" || bad "$s not in brain"
  grep -qE 'load_secrets|ADMIN_DB|init python' "$HERE/$s" && bad "$s loads an admin secret" || ok "$s loads no admin secret"
done
grep -q 'app.ingest.worker --once' "$HERE/ingest-worker.sh" && ok "worker: one pass per run" || bad "worker command"
grep -q 'app.launcher.admin ingest-expire' "$HERE/ingest-expire.sh" && ok "retention: ingest-expire" || bad "retention command"

echo "== $pass passed, $fail failed"
[ "$fail" -eq 0 ]
