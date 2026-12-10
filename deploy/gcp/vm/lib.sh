case "$(head -c 65536 "${BASH_SOURCE[0]:-$0}" 2>/dev/null)" in *$'\r'*) echo "refused: ${BASH_SOURCE[0]:-$0} has Windows (CRLF) line endings; check it out again with LF (.gitattributes)" >&2; exit 2;; esac #
# Sourced by the VM scripts. Loads the hosted settings, the secrets, and the routes table.
# Never echo anything from /run/int3/stack.env.
GCP_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_ROOT="$(cd "$GCP_ROOT/../.." && pwd)"
. "$GCP_ROOT/config.env"
export DEPLOY_PROJECT
SECRETS=/run/int3/stack.env
ROUTES="${INT3_ROUTES_FILE:-/var/lib/int3/routes.tsv}"   # <random-id> <local-port> <kind> <label>; not a secret, not public (override: tests only)
CADDYFILE="${INT3_CADDYFILE:-/var/lib/int3/caddy/Caddyfile}"   # bind-mounted (single file) into int3-caddy (override: tests only)
CADDY_CTR=int3-caddy
# The public URLs compose.hosted.yml requires (:?), written by stack-up.sh on every start so compose() works
# outside it too (RUNBOOK restore, `compose ps`, `compose logs`). Not secret; 0600 root anyway.
URLS_ENV=/var/lib/int3/local-urls.env
URL_VARS=(APP_ORIGIN KEY_INTAKE_BASE_URL LOCAL_MCP_URL LOCAL_MEMORY_URL)

load_secrets() { [ -r "$SECRETS" ] || { echo "$SECRETS missing: is int3-stack.service up?" >&2; return 1; }; set -a; . "$SECRETS"; set +a; }

new_id() { openssl rand -hex 8; }   # the hostname says nothing about the partner or the person

# route_id <kind> <port> <label>: the id for a label, created once and then stable.
route_id() {
  local kind="$1" port="$2" label="$3" id
  touch "$ROUTES"; chmod 600 "$ROUTES"
  id="$(awk -F'\t' -v l="$label" '$4==l{print $1; exit}' "$ROUTES")"
  if [ -z "$id" ]; then
    id="$(new_id)"
    printf '%s\t%s\t%s\t%s\n' "$id" "$port" "$kind" "$label" >> "$ROUTES"
  fi
  printf '%s' "$id"
}
public_url() { printf 'https://%s.%s' "$1" "$INT3_BASE_DOMAIN"; }

next_port() {   # per-user ingress ports, loopback only; Caddy is the only thing in front of them
  local max
  max="$(awk -F'\t' '$3=="user"{print $2}' "$ROUTES" 2>/dev/null | sort -n | tail -1)"
  echo $(( ${max:-9499} + 1 ))
}

# write_urls_env [file]: the URL_VARS from the environment (stack-up.sh just derived them) into $URLS_ENV,
# atomically and 0600. Refuses an empty one, so a broken start never records a blank URL.
write_urls_env() {
  local f="${1:-$URLS_ENV}" v tmp
  for v in "${URL_VARS[@]}"; do
    [ -n "${!v:-}" ] || { echo "write_urls_env: $v is empty; not writing $f" >&2; return 1; }
  done
  tmp="$(mktemp "$f.XXXXXX")" && chmod 600 "$tmp" || return 1
  for v in "${URL_VARS[@]}"; do printf '%s=%s\n' "$v" "${!v}"; done > "$tmp"
  mv -f "$tmp" "$f"
}

# Every compose call on the VM. key-intake and local-mode are profiles in the base file; the hosted stack
# runs both. $URLS_ENV, when present, supplies the public URLs; anything exported in the shell (stack-up.sh)
# wins over it. Without the file and without exports, compose fails on the first missing URL with the
# hint from compose.hosted.yml, so a first boot still cannot start with missing values.
#
# The two launcher edges read their allowlist once, at start, from a bind-mounted file, and compose does not
# notice a changed file. So every call passes each allowlist's sha256 as a label (compose.hosted.yml): a
# changed allowlist changes the label, and `compose up` recreates exactly that edge.
compose() {
  local envf=() g="$REPO_ROOT/deploy/hermes/gated"
  [ -r "$URLS_ENV" ] && envf=(--env-file "$URLS_ENV")
  (cd "$REPO_ROOT" &&
    LAUNCHER_EDGE_ALLOWLIST_SHA256="$(sha256sum < "$g/launcher-edge.allowlist" | cut -c1-64)" \
    LAUNCHER_EDGE_LOCAL_ALLOWLIST_SHA256="$(sha256sum < "$g/launcher-edge-local.allowlist" | cut -c1-64)" \
    docker compose "${envf[@]}" --profile key-intake --profile local-mode \
      -f deploy/hermes/docker-compose.yml -f deploy/gcp/compose.hosted.yml "$@")
}

render_caddy() {
  mkdir -p "$(dirname "$CADDYFILE")"
  python3 "$GCP_ROOT/caddy/render_caddy.py" --routes "$ROUTES" --base "$INT3_BASE_DOMAIN" \
    --issuer "${1:-production}" --out "$CADDYFILE"
}

# ── Caddy on update (update.sh) ─────────────────────────────────────────────────────────────────────────────
# update.sh used to leave the Caddyfile alone, so a renderer change (M6-D12) never reached the VM; 2026-12-10
# also showed that the Caddyfile is a SINGLE-FILE bind mount: the container keeps the inode it started with, so
# a replaced file (install, mv) is invisible to `caddy reload`. Hence: write in place, then check what Caddy
# actually runs, not just the file.

# caddy_issuer: the issuer the live Caddyfile was rendered with (enable-tls.sh chose it).
caddy_issuer() {
  if grep -q 'acme-staging' "$CADDYFILE"; then echo staging
  elif grep -q 'issuer internal' "$CADDYFILE"; then echo internal
  else echo production; fi
}

# caddy_running_is <file inside the container>: Caddy's running config (admin API) equals that Caddyfile adapted.
caddy_running_is() {
  local d rc
  d="$(mktemp -d)"
  docker exec "$CADDY_CTR" caddy adapt --config "$1" --adapter caddyfile > "$d/want" 2>/dev/null \
    && docker exec "$CADDY_CTR" curl -fsS --max-time 5 http://127.0.0.1:2019/config/ > "$d/got" 2>/dev/null \
    && python3 -c 'import json,sys; a,b=(json.load(open(p)) for p in sys.argv[1:]); sys.exit(0 if a == b else 1)' "$d/want" "$d/got"
  rc=$?; rm -rf "$d"; return $rc
}

# caddy_update <sha>: render the Caddyfile with <sha>'s renderer and bring Caddy to it, BEFORE the brain moves.
# Unchanged: nothing is touched. Changed: validated in the container, written in place (same inode), reloaded,
# and the running config checked; if Caddy still runs the old one, restart it and check again. Any failure
# returns non-zero with the previous Caddyfile back in force, and update.sh stops before the brain update.
# No Caddyfile yet (TLS not enabled): skipped. Prints no hostname.
caddy_update() {
  local sha="$1" d issuer
  [ -f "$CADDYFILE" ] || { echo "[update] caddy: no Caddyfile yet (enable-tls.sh renders it); skipped"; return 0; }
  d="$(mktemp -d)"
  issuer="$(caddy_issuer)"
  if ! git -C "$REPO_ROOT" show "$sha:deploy/gcp/caddy/render_caddy.py" > "$d/render.py" 2>/dev/null \
     || ! python3 "$d/render.py" --routes "$ROUTES" --base "$INT3_BASE_DOMAIN" --issuer "$issuer" --out "$d/Caddyfile" >/dev/null 2>&1; then
    echo "[update] caddy: rendering with ${sha:0:7}'s renderer failed; nothing changed" >&2; rm -rf "$d"; return 1
  fi
  if cmp -s "$d/Caddyfile" "$CADDYFILE"; then
    echo "[update] caddy: Caddyfile unchanged ($issuer)"; rm -rf "$d"; return 0
  fi
  [ "$(docker inspect -f '{{.State.Running}}' "$CADDY_CTR" 2>/dev/null)" = true ] \
    || { echo "[update] caddy: the Caddyfile changes but $CADDY_CTR is not running; nothing changed" >&2; rm -rf "$d"; return 1; }
  if ! docker cp "$d/Caddyfile" "$CADDY_CTR:/tmp/Caddyfile.next" >/dev/null 2>&1 \
     || ! docker exec "$CADDY_CTR" caddy validate --config /tmp/Caddyfile.next --adapter caddyfile >/dev/null 2>&1; then
    echo "[update] caddy: ${sha:0:7}'s Caddyfile is INVALID; nothing changed" >&2; rm -rf "$d"; return 1
  fi
  cp -p "$CADDYFILE" "$d/previous"
  cat "$d/Caddyfile" > "$CADDYFILE"   # truncate + write: same inode, so the bind mount sees it
  docker exec "$CADDY_CTR" caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1
  if caddy_running_is /tmp/Caddyfile.next; then
    echo "[update] caddy: Caddyfile changed ($issuer); reloaded, running config verified"
  else
    echo "[update] caddy: running config is not the new one after reload; restarting $CADDY_CTR"
    docker restart "$CADDY_CTR" >/dev/null 2>&1
    local i; for i in 1 2 3 4 5 6 7 8 9 10; do caddy_running_is /tmp/Caddyfile.next && break; sleep 1; done
    if caddy_running_is /tmp/Caddyfile.next; then
      echo "[update] caddy: Caddyfile changed ($issuer); restarted, running config verified"
    else
      echo "[update] caddy: still not the new config after a restart; putting the previous Caddyfile back" >&2
      cat "$d/previous" > "$CADDYFILE"
      docker restart "$CADDY_CTR" >/dev/null 2>&1
      rm -rf "$d"; return 1
    fi
  fi
  docker exec "$CADDY_CTR" rm -f /tmp/Caddyfile.next >/dev/null 2>&1
  rm -rf "$d"; return 0
}
