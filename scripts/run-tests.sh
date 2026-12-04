#!/usr/bin/env bash
# Run int3's test suites against the CURRENT checkout. Each image a suite runs in is rebuilt first and
# its int3.source label checked against the checkout, so a stale image fails loudly instead of
# testing old code.
#
#   scripts/run-tests.sh                 # every suite
#   scripts/run-tests.sh backend mcp     # some suites: backend mcp proxy caddy shell
#   PYTEST_ARGS='-m "not llm" -k compat' scripts/run-tests.sh backend
#
# Needs the dev stack's database (docker compose --profile dev up -d) for the backend suite.
# Backend tests run in a NEW tools container (docker compose run --rm), never by exec'ing into a
# long-running one, and tests/conftest.py also refuses to run if the image's code differs from the
# checkout mounted at /repo. Exits non-zero if any suite fails.
set -u
cd "$(dirname "$0")/.."
HOST_PWD=$(pwd -W 2>/dev/null || pwd)
[ -n "${PYTEST_ARGS+set}" ] || PYTEST_ARGS='-m "not llm"'
PYTEST_PIN=pytest==8.4.2
# Git Bash on Windows rewrites /container/paths in arguments; not for docker. Only docker gets this:
# the shell tests need the rewriting.
dk() { MSYS_NO_PATHCONV=1 docker "$@"; }

# The checkout identity: the commit, plus "-dirty-<hash of the uncommitted changes>" if any.
source_id() {
  local head dirty
  head=$(git rev-parse HEAD)
  dirty=$(git status --porcelain --untracked-files=all -- "$@")
  if [ -n "$dirty" ]; then
    head="$head-dirty-$( { git diff HEAD -- "$@"; git ls-files -o --exclude-standard -- "$@" | xargs -r cat; } \
      | git hash-object --stdin | cut -c1-12)"
  fi
  echo "$head"
}

# label_check <what> <expected> <actual>: refuse to test an image built from another checkout.
label_check() {
  if [ "$2" != "$3" ]; then
    echo "STALE IMAGE: $1 is labelled '${3:-<none>}', the checkout is '$2'. Not running its tests." >&2
    return 1
  fi
  echo "image $1: int3.source = $3 (matches the checkout)"
}

declare -A RESULT
fail=0
record() { RESULT[$1]=$2; [ "$2" = PASS ] || fail=1; }

suite_backend() {
  local want got
  want=$(source_id backend libs seed)
  dk compose --profile tools build --build-arg INT3_SOURCE="$want" tools || return 1
  got=$(dk compose --profile tools run --rm --no-deps -T tools printenv INT3_SOURCE | tr -d '\r')
  label_check tools "$want" "$got" || return 1
  # Bring the dev database to the current schema, as the stack's init service does, and the already
  # provisioned fixture tenants to the current tenant schema (as a deploy's `migrate` does).
  dk compose --profile tools run --rm -T tools python -m app.tenants.admin init || return 1
  dk compose --profile tools run --rm -T tools python -m app.tenants.admin migrate || return 1
  eval "dk compose --profile tools run --rm -T tools python -m pytest -q -p no:cacheprovider $PYTEST_ARGS"
}

suite_mcp() {
  local want got img=int3-test-brain-mcp
  want=$(source_id deploy/hermes/brain-mcp)
  dk build -q --label int3.source="$want" -t $img deploy/hermes/brain-mcp >/dev/null || return 1
  got=$(dk image inspect -f '{{index .Config.Labels "int3.source"}}' $img)
  label_check $img "$want" "$got" || return 1
  # The test imports local_server from the mounted checkout; the image supplies the pinned deps.
  dk run --rm -v "$HOST_PWD/deploy/hermes/brain-mcp:/t:ro" -w /t -e PYTHONDONTWRITEBYTECODE=1 \
    --entrypoint sh $img -c "pip install -q --disable-pip-version-check --root-user-action=ignore \
      $PYTEST_PIN && python -m pytest -q -p no:cacheprovider test_local_server.py"
}

# Stdlib-only suites: run straight from the checkout (mounted whole and read-only, as some tests
# read files elsewhere in the repo), so they can't be stale.
suite_stdlib() {
  dk run --rm -v "$HOST_PWD:/repo:ro" -w "/repo/$1" -e PYTHONDONTWRITEBYTECODE=1 python:3.12-slim \
    sh -c "pip install -q --disable-pip-version-check --root-user-action=ignore $PYTEST_PIN \
      && python -m pytest -q -p no:cacheprovider ."
}
suite_proxy() { suite_stdlib deploy/hermes/gated; }
suite_caddy() { suite_stdlib deploy/gcp/caddy; }

suite_shell() {
  local t rc=0
  for t in deploy/gcp/vm/test_*.sh; do
    echo "--- $t"
    bash "$t" || { echo "FAILED: $t"; rc=1; }
  done
  for t in deploy/gcp/vm/*.sh; do bash -n "$t" || { echo "SYNTAX: $t"; rc=1; }; done
  return $rc
}

suites=("$@")
[ ${#suites[@]} -eq 0 ] && suites=(backend mcp proxy caddy shell)
for s in "${suites[@]}"; do
  case $s in backend|mcp|proxy|caddy|shell) ;; *) echo "unknown suite: $s" >&2; exit 2 ;; esac
  echo "===== $s"
  if "suite_$s"; then record "$s" PASS; else record "$s" FAIL; fi
done

echo
echo "===== summary (checkout $(source_id .))"
for s in "${suites[@]}"; do printf '%-8s %s\n' "$s" "${RESULT[$s]}"; done
exit $fail
