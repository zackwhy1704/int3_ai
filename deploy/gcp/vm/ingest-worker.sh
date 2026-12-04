#!/usr/bin/env bash
case "$(head -c 65536 "${BASH_SOURCE[0]:-$0}" 2>/dev/null)" in *$'\r'*) echo "refused: ${BASH_SOURCE[0]:-$0} has Windows (CRLF) line endings; check it out again with LF (.gitattributes)" >&2; exit 2;; esac #
# M5 ingestion worker (int3-ingest-worker.timer, every 10 minutes): read the forwarding mailbox, turn each
# forward into an item or drop it, then propose from pending items (backend/app/ingest/worker.py). Runs in
# the brain container as the brain's own roles (app_control + each tenant's ingest role): no admin secret is
# loaded. Prints counts only. With no INGEST_MAILBOX configured it only processes items already waiting.
set -euo pipefail
umask 077
. "$(dirname "$0")/lib.sh"
docker exec "$DEPLOY_PROJECT-brain-1" python -m app.ingest.worker --once
touch /var/lib/int3/last-ingest-worker.ok
