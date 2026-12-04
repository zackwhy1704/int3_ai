#!/usr/bin/env bash
# Every deploy/update script refuses to run with Windows (CRLF) line endings, before it runs anything.
# (2026-12-04: a deploy script saved with CRLF and piped to bash failed at its first `cd`, by luck before
# changing anything.) For each script under deploy/gcp and deploy/gcp/vm (tests excepted):
#   - it carries the guard (so a new script cannot forget it);
#   - a CRLF copy exits 2 with "CRLF" and runs no command (every command it could call is a stub that logs);
#   - on the LF original the guard line passes (only that line is run: the scripts change system state).
# Run from anywhere: bash deploy/gcp/vm/test_crlf_guard.sh
set -uo pipefail
unset MSYS_NO_PATHCONV
HERE="$(cd "$(dirname "$0")" && pwd)"; GCP="$(cd "$HERE/.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
fail=0; pass=0
ok()  { pass=$((pass+1)); echo "ok   $1"; }
bad() { fail=$((fail+1)); echo "FAIL $1"; }

# Stubs for everything a deploy script might call first; each one logs that it ran.
mkdir -p "$T/bin"; LOG="$T/calls.log"
for c in git docker systemctl curl gcloud gsutil install sudo psql openssl caddy jq python3 tar; do
  printf '#!/bin/sh\necho "%s $*" >> "%s"\nexit 1\n' "$c" "$LOG" > "$T/bin/$c"; chmod +x "$T/bin/$c"
done

scripts=()
for f in "$GCP"/*.sh "$HERE"/*.sh; do
  case "$(basename "$f")" in test_*) continue ;; esac
  scripts+=("$f")
done
[ "${#scripts[@]}" -ge 10 ] && ok "found ${#scripts[@]} deploy scripts" || bad "found only ${#scripts[@]} deploy scripts"

for f in "${scripts[@]}"; do
  name="${f#"$GCP"/}"
  grep -q 'has Windows (CRLF) line endings' "$f" && ok "$name carries the guard" || bad "$name has no CRLF guard"
  # the guard is the first command: line 1 (lib.sh, sourced) or line 2 (after the shebang)
  first_cmd="$(grep -nv '^#' "$f" | head -1 | cut -d: -f1)"
  [ "$first_cmd" -le 2 ] && grep -nv '^#' "$f" | head -1 | grep -q 'CRLF' \
    && ok "$name: the guard is its first command" || bad "$name: something runs before the guard"

  mkdir -p "$T/crlf/$(dirname "$name")"; crlf="$T/crlf/$name"
  sed 's/$/\r/' "$f" > "$crlf"
  : > "$LOG"
  ( cd "$T"; PATH="$T/bin:$PATH" bash "$crlf" a1b2c3d >"$T/out" 2>&1 ); rc=$?
  if [ "$rc" -eq 2 ] && grep -q 'CRLF' "$T/out" && [ ! -s "$LOG" ]; then
    ok "$name with CRLF: refused (exit 2), nothing ran"
  else
    bad "$name with CRLF: exit $rc, calls: $(tr '\n' ';' < "$LOG"), out: $(head -c 200 "$T/out")"
  fi

  # LF: only the guard line runs (the real scripts change system state), aimed at the real file.
  guard="$(grep -m1 'has Windows (CRLF) line endings' "$f")"
  ( cd "$T"; set -- "$f"; eval "${guard//\$\{BASH_SOURCE\[0\]:-\$0\}/\"\$1\"}" ) >"$T/out" 2>&1; rc=$?
  [ "$rc" -eq 0 ] && [ ! -s "$T/out" ] && ok "$name with LF: the guard lets it run" || bad "$name with LF: guard exit $rc: $(cat "$T/out")"
done

echo "== $pass passed, $fail failed"
[ "$fail" -eq 0 ]
