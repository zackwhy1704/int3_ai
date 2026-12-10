#!/usr/bin/env bash
# Tests for update.sh (deploy plan step 0: pinned updates). Runs the REAL update.sh + lib.sh against a
# throwaway "origin" and VM checkout under a temp dir, with systemctl/install stubbed on PATH (no
# root, no network, nothing outside the temp dir). Run from anywhere:  bash deploy/gcp/vm/test_update.sh
set -uo pipefail
unset MSYS_NO_PATHCONV  # Git Bash on Windows: let it convert the temp paths for git.exe (no-op elsewhere)
HERE="$(cd "$(dirname "$0")" && pwd)"; GCP_SRC="$(cd "$HERE/.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
fail=0; pass=0
ok()  { pass=$((pass+1)); echo "ok   $1"; }
bad() { fail=$((fail+1)); echo "FAIL $1"; }

# --- origin: two commits on the branch, one commit off it -------------------------------------
. "$GCP_SRC/config.env"   # INT3_REF
G="git -c core.autocrlf=false -c user.email=t@example.invalid -c user.name=test -c init.defaultBranch=main -c commit.gpgsign=false"
$G init -q "$T/origin"
mkdir -p "$T/origin/deploy/gcp/vm" "$T/origin/deploy/gcp/systemd" "$T/origin/deploy/gcp/caddy"
cp "$GCP_SRC/config.env" "$T/origin/deploy/gcp/"
cp "$GCP_SRC/caddy/render_caddy.py" "$T/origin/deploy/gcp/caddy/"
cp "$HERE/update.sh" "$HERE/lib.sh" "$T/origin/deploy/gcp/vm/"
cp "$GCP_SRC"/systemd/*.service "$GCP_SRC"/systemd/*.timer "$T/origin/deploy/gcp/systemd/"
( cd "$T/origin" && $G checkout -q -b "$INT3_REF" && $G add -A && $G commit -qm one )
OLD="$(git -C "$T/origin" rev-parse HEAD)"
( cd "$T/origin" && echo two > two.txt && $G add two.txt && $G commit -qm two )
HEAD_SHA="$(git -C "$T/origin" rev-parse HEAD)"
( cd "$T/origin" && $G checkout -q -b elsewhere "$OLD" && echo x > x.txt && $G add x.txt && $G commit -qm off \
  && $G checkout -q "$INT3_REF" )
OFF="$(git -C "$T/origin" rev-parse elsewhere)"
git -C "$T/origin" update-ref -d refs/heads/elsewhere  # gone from origin, kept in its object store
# NEW: a renderer change on the branch (its Caddyfile differs); BAD: then a renderer that emits an invalid one
R="deploy/gcp/caddy/render_caddy.py"
( cd "$T/origin" && sed -i 's|return "\\n".join(out)$|return "\\n".join(out) + "# new rule\\n"|' "$R" && grep -q '# new rule' "$R" \
  && $G commit -qam new-renderer )
NEW="$(git -C "$T/origin" rev-parse HEAD)"
( cd "$T/origin" && sed -i 's|+ "# new rule\\n"|+ "INVALID-DIRECTIVE\\n"|' "$R" && grep -q 'INVALID-DIRECTIVE' "$R" && $G commit -qam bad-renderer )
BAD="$(git -C "$T/origin" rev-parse HEAD)"
[ "$NEW" != "$HEAD_SHA" ] && [ "$BAD" != "$NEW" ] || { echo "FAIL test setup: renderer commits"; exit 1; }

# --- the VM checkout, at OLD; stubs log what would have run ---------------------------------------
git -c core.autocrlf=false clone -q --branch "$INT3_REF" "$T/origin" "$T/vm"; git -C "$T/vm" checkout -q --detach "$OLD"
mkdir -p "$T/bin"; LOG="$T/calls.log"
printf '#!/bin/sh\necho "systemctl $*" >> "%s"\n' "$LOG" > "$T/bin/systemctl"
printf '#!/bin/sh\necho "install $*" >> "%s"\n' "$LOG" > "$T/bin/install"
chmod +x "$T/bin/systemctl" "$T/bin/install"
for c in python3 python py; do  # the first python that really runs (Windows has a python3 Store alias)
  command -v "$c" >/dev/null && "$c" -c 'import sys' >/dev/null 2>&1 && { REALPY="$(command -v "$c")"; break; }
done
printf '#!/bin/sh
exec "%s" "$@"
' "$REALPY" > "$T/bin/python3"
# int3-caddy, simulated: the container's /etc/caddy/Caddyfile is a HARD LINK to the host file, like the real
# single-file bind mount (an in-place write shows through, a replaced file does not); "adapt" = a digest of the
# file; reload loads what the container sees; restart re-binds the mount (unless restart-broken).
CTR="$T/ctr"; mkdir -p "$CTR/tmp"
cat > "$T/bin/docker" <<'EOF'
#!/usr/bin/env bash
echo "docker $*" >> "$LOG"
map() { case "$1" in /etc/caddy/Caddyfile) echo "$CTR/etc_Caddyfile" ;; /tmp/*) echo "$CTR/tmp/${1#/tmp/}" ;; esac; }
adapt() { printf '{"apps":{"digest":"%s"}}' "$(sha256sum < "$1" | cut -c1-64)"; }
case "$1" in
  inspect) [ -f "$CTR/stopped" ] && echo false || echo true ;;
  cp) cp "$2" "$(map "${3#*:}")" ;;
  restart) [ -f "$CTR/restart-broken" ] || ln -f "$INT3_CADDYFILE" "$CTR/etc_Caddyfile"; adapt "$CTR/etc_Caddyfile" > "$CTR/running" ;;
  exec) shift 2
    case "$1 $2" in
      "caddy validate") ! grep -q INVALID "$(map "$4")" ;;
      "caddy adapt") adapt "$(map "$4")" ;;
      "caddy reload") adapt "$CTR/etc_Caddyfile" > "$CTR/running" ;;
      "curl -fsS") cat "$CTR/running" ;;
      "rm -f") rm -f "$(map "$3")" ;;
    esac ;;
esac
EOF
chmod +x "$T/bin/docker"
printf '%s	9001	launcher	launcher
%s	9002	local	local
' 0123456789abcdef fedcba9876543210 > "$T/routes.tsv"
export LOG CTR INT3_ROUTES_FILE="$T/routes.tsv" INT3_CADDYFILE="$T/no-caddyfile-yet"

run() {  # run <args...>: prints exit code; output in $T/out
  : > "$LOG"
  ( cd /; PATH="$T/bin:$PATH" bash "$T/vm/deploy/gcp/vm/update.sh" "$@" ) > "$T/out" 2>&1; echo $?
}
at() { git -C "$T/vm" rev-parse HEAD; }
unchanged() { [ "$(at)" = "$OLD" ] && [ ! -s "$LOG" ]; }

c=$(run);                         [ "$c" = 2 ] && unchanged && grep -q "usage: update.sh <commit-sha>" "$T/out" && ok "no argument -> usage, exit 2, nothing changed" || bad "no argument (exit $c)"
c=$(run "$HEAD_SHA" "$OLD");      [ "$c" = 2 ] && unchanged && ok "two arguments -> refused" || bad "two arguments (exit $c)"
c=$(run "$INT3_REF");             [ "$c" = 2 ] && unchanged && grep -q "is not a commit SHA" "$T/out" && ok "branch name -> refused, nothing changed" || bad "branch name (exit $c)"
c=$(run "HEAD");                  [ "$c" = 2 ] && unchanged && ok "HEAD -> refused" || bad "HEAD (exit $c)"
c=$(run "${HEAD_SHA^^}");         [ "$c" = 2 ] && unchanged && ok "uppercase SHA -> refused" || bad "uppercase (exit $c)"
c=$(run "abc12");                 [ "$c" = 2 ] && unchanged && ok "5-char SHA -> refused" || bad "short (exit $c)"
c=$(run "deadbeefdeadbeef");      [ "$c" = 1 ] && unchanged && grep -q "not found after fetching" "$T/out" && ok "unknown SHA -> refused, nothing changed" || bad "unknown SHA (exit $c)"
c=$(run "$OFF");                  [ "$c" = 1 ] && unchanged && grep -q "is not on $INT3_REF" "$T/out" && ok "commit not on the branch -> refused, nothing changed" || bad "off-branch (exit $c: $(cat "$T/out"))"
c=$(run "${HEAD_SHA:0:7}");       [ "$c" = 0 ] && [ "$(at)" = "$HEAD_SHA" ] && grep -q "systemctl restart int3-stack.service" "$LOG" \
                                    && grep -q "\[update\] ${OLD:0:7} -> ${HEAD_SHA:0:7}" "$T/out" && ok "short SHA of the branch head -> checked out, stack restarted" || bad "head (exit $c: $(cat "$T/out"))"
c=$(run "$OLD");                  [ "$c" = 0 ] && [ "$(at)" = "$OLD" ] && grep -q "systemctl restart int3-stack.service" "$LOG" && ok "older commit on the branch (rollback) -> checked out" || bad "rollback (exit $c)"

grep -q "caddy: no Caddyfile yet" "$T/out" && ok "no Caddyfile yet (TLS not enabled) -> Caddy skipped, update goes on" || bad "no Caddyfile: $(cat "$T/out")"

# --- Caddy: update.sh brings it to the TARGET commit's Caddyfile before the brain moves ------------------------
render_with() {  # render_with <sha> <out>: that commit's renderer on the test routes (production issuer)
  git -C "$T/origin" show "$1:deploy/gcp/caddy/render_caddy.py" > "$T/r.py"
  "$REALPY" "$T/r.py" --routes "$T/routes.tsv" --base "$INT3_BASE_DOMAIN" --issuer production --out "$2" >/dev/null
}
caddy_at() {  # the VM at OLD; the live Caddyfile is <sha>'s render, mounted into int3-caddy and running
  git -C "$T/vm" checkout -q --detach "$OLD"
  export INT3_CADDYFILE="$T/Caddyfile"
  rm -f "$INT3_CADDYFILE" "$CTR/etc_Caddyfile" "$CTR/stopped" "$CTR/restart-broken" "$CTR"/tmp/*
  render_with "$1" "$INT3_CADDYFILE"; ln "$INT3_CADDYFILE" "$CTR/etc_Caddyfile"
  "$T/bin/docker" exec int3-caddy caddy reload; cp "$INT3_CADDYFILE" "$T/before"; INODE="$(stat -c %i "$INT3_CADDYFILE")"
}
stale_mount() { rm -f "$CTR/etc_Caddyfile"; cp "$INT3_CADDYFILE" "$CTR/etc_Caddyfile"; }  # container holds an old inode
digest() { sha256sum < "$1" | cut -c1-64; }
line() { grep -n "$1" "$LOG" | head -1 | cut -d: -f1; }
render_with "$NEW" "$T/want-new"
cmp -s "$T/want-new" "$(render_with "$OLD" "$T/want-old"; echo "$T/want-old")" && bad "test setup: NEW renders the same as OLD" || ok "test setup: NEW's renderer changes the Caddyfile"

# unchanged: nothing is touched
caddy_at "$OLD"; c=$(run "$HEAD_SHA")
[ "$c" = 0 ] && [ "$(at)" = "$HEAD_SHA" ] && grep -q "caddy: Caddyfile unchanged (production)" "$T/out" \
  && ! grep -qE "docker (cp|restart)|caddy (validate|reload)" "$LOG" && cmp -s "$INT3_CADDYFILE" "$T/before" \
  && grep -q "systemctl restart int3-stack.service" "$LOG" \
  && ok "unchanged Caddyfile -> no copy, validate, reload or restart; the update goes on" || bad "unchanged (exit $c): $(cat "$T/out")"

# changed: validated, written IN PLACE, reloaded, running config verified, all before the brain update
caddy_at "$OLD"; c=$(run "$NEW")
[ "$c" = 0 ] && [ "$(at)" = "$NEW" ] && ok "changed -> updated to the target" || bad "changed (exit $c): $(cat "$T/out")"
cmp -s "$INT3_CADDYFILE" "$T/want-new" && ok "changed -> the live Caddyfile is the TARGET's render" || bad "changed: live file is not the target's render"
[ "$(stat -c %i "$INT3_CADDYFILE")" = "$INODE" ] && ok "changed -> written in place (same inode as the bind mount)" || bad "changed: inode changed"
grep -q "\"digest\":\"$(digest "$T/want-new")\"" "$CTR/running" && ok "changed -> Caddy RUNS the new config" || bad "changed: running config is not the new one"
grep -q "caddy validate --config /tmp/Caddyfile.next" "$LOG" && ! grep -q "docker restart" "$LOG" \
  && grep -q "Caddyfile changed (production); reloaded, running config verified" "$T/out" \
  && ok "changed -> validated in the container, reloaded, no restart needed" || bad "changed: $(cat "$T/out")"
[ -n "$(line 'caddy reload')" ] && [ "$(line 'caddy reload')" -lt "$(line 'systemctl restart int3-stack.service')" ] \
  && ok "changed -> Caddy before the brain update" || bad "changed: order $(cat "$LOG")"

# changed, but the container still holds the old inode (a file once replaced by install/mv): restart, verify
caddy_at "$OLD"; stale_mount; c=$(run "$NEW")
[ "$c" = 0 ] && [ "$(at)" = "$NEW" ] && grep -q "running config is not the new one after reload; restarting" "$T/out" \
  && grep -q "docker restart int3-caddy" "$LOG" && grep -q "restarted, running config verified" "$T/out" \
  && grep -q "\"digest\":\"$(digest "$T/want-new")\"" "$CTR/running" \
  && ok "stale bind mount -> reload is not enough, restart, then verified" || bad "stale mount (exit $c): $(cat "$T/out")"

# invalid: abort BEFORE the checkout and the brain update; nothing changed
caddy_at "$OLD"; c=$(run "$BAD")
[ "$c" = 1 ] && [ "$(at)" = "$OLD" ] && cmp -s "$INT3_CADDYFILE" "$T/before" && grep -q "Caddyfile is INVALID; nothing changed" "$T/out" \
  && grep -q "stopped before the update" "$T/out" && ! grep -qE "systemctl|install|caddy reload|docker restart" "$LOG" \
  && ok "invalid Caddyfile -> refused before checkout and brain update; nothing changed" || bad "invalid (exit $c): $(cat "$T/out"; cat "$LOG")"

# even a restart cannot load it: previous Caddyfile back, no brain update
caddy_at "$OLD"; stale_mount; touch "$CTR/restart-broken"; c=$(run "$NEW")
[ "$c" = 1 ] && [ "$(at)" = "$OLD" ] && cmp -s "$INT3_CADDYFILE" "$T/before" && grep -q "putting the previous Caddyfile back" "$T/out" \
  && ! grep -q "systemctl restart int3-stack" "$LOG" \
  && ok "new config never runs -> previous Caddyfile restored, stopped before the brain update" || bad "restart-broken (exit $c): $(cat "$T/out")"

# Caddy not running and the file would change: stop, nothing changed
caddy_at "$OLD"; touch "$CTR/stopped"; c=$(run "$NEW")
[ "$c" = 1 ] && [ "$(at)" = "$OLD" ] && cmp -s "$INT3_CADDYFILE" "$T/before" && grep -q "is not running; nothing changed" "$T/out" \
  && ok "Caddy down + a change -> stopped, nothing changed" || bad "caddy down (exit $c): $(cat "$T/out")"
hasnt_host=1; grep -qF "$INT3_BASE_DOMAIN" "$T/out" && hasnt_host=0
[ "$hasnt_host" = 1 ] && ok "no hostname in update.sh's output" || bad "hostname printed"

echo "$pass passed, $fail failed"
[ "$fail" -eq 0 ]
