#!/usr/bin/env bash
# Runs the end-to-end suite on the Linux test server for the commit checked out here, from any
# machine and any worktree. Nothing runs locally: the commit is sent over SSH and e2e/run.sh runs there.
#
#   e2e/remote.sh [run.sh command and args]     default: all
#   e2e/remote.sh code -k memory                e.g. only the memory stories
#   e2e/remote.sh build                         rebuild the images after changing e2e/images
#   e2e/remote.sh explore start 8               open an exploratory run (see .claude/skills/explore)
#
# The server comes from E2E_HOST or, once set, `git config e2e.host user@server`.
# Its checkout lives in E2E_REMOTE_DIR (default ~/memorymesh-e2e/checkout) and is created if missing.
set -euo pipefail

die() { echo "e2e: $*" >&2; exit 2; }

HOST=${E2E_HOST:-$(git config --get e2e.host || true)}
[ -n "$HOST" ] || die "no test server set; run: git config e2e.host user@server (or set E2E_HOST)."
DIR=${E2E_REMOTE_DIR:-memorymesh-e2e/checkout}
[ $# -gt 0 ] || set -- all

# An open exploratory run keeps using the scripts of the commit it tests, wherever the checkout
# has moved since, so these calls go straight to that run's copy of run.sh (standard input included).
if [ "$1" = explore ] && [ -n "${2:-}" ] && [ "$2" != start ]; then
  [ -n "${3:-}" ] || die "give the run, e.g.: e2e/remote.sh explore $2 explore-20261207-230000"
  RUNS_DIR=${E2E_REMOTE_RUNS:-memorymesh-e2e/runs}
  exec ssh -o BatchMode=yes "$HOST" "bash $(printf '%q' "$RUNS_DIR/$3/src/e2e/run.sh") $(printf '%q ' "$@")"
fi

[ -z "$(git status --porcelain --untracked-files=no)" ] || die "commit your changes first; the suite tests commits."
SHA=$(git rev-parse HEAD)
echo "e2e: sending $(git log -1 --format='%h %s') to $HOST"

# The whole branch history goes over as a bundle; the server checks out exactly this commit.
# One run at a time on the server: a second caller waits for the first to finish.
REMOTE='
  set -euo pipefail
  dir=$1 sha=$2; shift 2
  mkdir -p "$dir"
  bundle=$(mktemp)
  trap "rm -f \"$bundle\"" EXIT
  cat > "$bundle"
  exec 9>"$dir/../.e2e-remote.lock"
  flock -n 9 || { echo "e2e: another run is using the server; waiting for it to finish."; flock 9; }
  cd "$dir"
  [ -d .git ] || git init -q
  git fetch -q "$bundle" HEAD
  git checkout -q --detach "$sha"
  e2e/run.sh "$@"
'
git bundle create - HEAD 2>/dev/null \
  | ssh -o BatchMode=yes "$HOST" "bash -c $(printf '%q' "$REMOTE") e2e-remote $(printf '%q ' "$DIR" "$SHA" "$@")"
