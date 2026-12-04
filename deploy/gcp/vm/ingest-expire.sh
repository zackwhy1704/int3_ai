#!/usr/bin/env bash
case "$(head -c 65536 "${BASH_SOURCE[0]:-$0}" 2>/dev/null)" in *$'\r'*) echo "refused: ${BASH_SOURCE[0]:-$0} has Windows (CRLF) line endings; check it out again with LF (.gitattributes)" >&2; exit 2;; esac #
# M5 ingestion retention (int3-ingest-expire.timer, daily): item text after INGEST_TEXT_DAYS (14), item
# metadata that never became a proposal after INGEST_META_DAYS (90), audit rows after INGEST_AUDIT_DAYS (365)
# (backend/app/ingest/store.py::expire). The brain's own roles, no admin secret. Prints counts only.
set -euo pipefail
umask 077
. "$(dirname "$0")/lib.sh"
docker exec "$DEPLOY_PROJECT-brain-1" python -m app.launcher.admin ingest-expire
touch /var/lib/int3/last-ingest-expire.ok
