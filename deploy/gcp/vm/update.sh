#!/usr/bin/env bash
case "$(head -c 65536 "${BASH_SOURCE[0]:-$0}" 2>/dev/null)" in *$'\r'*) echo "refused: ${BASH_SOURCE[0]:-$0} has Windows (CRLF) line endings; check it out again with LF (.gitattributes)" >&2; exit 2;; esac #
# On request only (the VM never auto-updates): move to ONE EXPLICIT, reviewed commit, then rebuild and
# restart the shared stack. Per-user containers keep running. Prints the before and after commits.
# Before the checkout it brings Caddy to the target commit's Caddyfile (lib.sh caddy_update): unchanged ->
# nothing; changed -> validated, written in place, reloaded, running config verified (restart if needed).
# Updating a per-user gated image needs that user re-provisioned (see RUNBOOK.md).
#
#   sudo bash /opt/int3/deploy/gcp/vm/update.sh <commit-sha>
#
# Pinned on purpose: INT3_REF (config.env) is only where commits are fetched FROM. Moving to "the
# latest commit of the branch" deployed whatever had been pushed last (docs/LOCAL_MODE_DEPLOY_PLAN.md,
# "Risk found while reading"). The commit must be a hex SHA (7-40 chars, no branch or tag names) and
# must be on INT3_REF, so a typo or a commit from elsewhere is refused before anything changes.
set -euo pipefail
usage() { echo "usage: update.sh <commit-sha>   (a commit on $INT3_REF; see RUNBOOK.md \"Update\")" >&2; exit 2; }
. "$(dirname "$0")/lib.sh"
[ "$#" -eq 1 ] || usage
want="$1"
[[ "$want" =~ ^[0-9a-f]{7,40}$ ]] || { echo "[update] refused: '$want' is not a commit SHA (7-40 lowercase hex)" >&2; usage; }
cd "$REPO_ROOT"
before="$(git rev-parse --short HEAD)"
git fetch -q origin "$INT3_REF"
sha="$(git rev-parse -q --verify "$want^{commit}" 2>/dev/null)" \
  || { echo "[update] refused: commit $want not found after fetching $INT3_REF" >&2; exit 1; }
git merge-base --is-ancestor "$sha" FETCH_HEAD \
  || { echo "[update] refused: $want is not on $INT3_REF" >&2; exit 1; }
# Caddy first, with the TARGET's renderer (lib.sh caddy_update): an invalid or unappliable Caddyfile stops
# here, before the checkout and the brain update; new edges must never run behind an old Caddyfile (M6-D12).
caddy_update "$sha" || { echo "[update] stopped before the update: Caddy (above); still at $before" >&2; exit 1; }
git checkout -q --detach "$sha"
install -m 0644 deploy/gcp/systemd/*.service deploy/gcp/systemd/*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now int3-backup.timer int3-restore-test.timer int3-backup-metrics.timer int3-purge-memories.timer int3-ingest-worker.timer int3-ingest-expire.timer
echo "[update] $before -> $(git rev-parse --short HEAD)"
systemctl restart int3-stack.service
