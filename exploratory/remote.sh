#!/usr/bin/env bash
# Runs exploratory/run.sh on the Linux test server for the commit checked out here, from any
# machine and any worktree. Nothing runs locally: the commit is sent over SSH and run.sh runs there.
#
#   exploratory/remote.sh start 8                       open an 8-hour exploratory run (see .claude/skills/explore)
#   exploratory/remote.sh exec <run> <box> box.py ...   act on an open run (also box, finding, verify, suite, list, stop, report)
#   exploratory/remote.sh [run.sh command and args]     the fixed e2e suite on its own; default: all
#   exploratory/remote.sh code -k memory                e.g. only the memory stories
#   exploratory/remote.sh build                         rebuild the images after changing exploratory/images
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
case $1 in
  box|exec|finding|verify|suite|list|stop|report)
    [ -n "${2:-}" ] || die "give the run, e.g.: exploratory/remote.sh $1 explore-20261207-230000"
    RUNS_DIR=${E2E_REMOTE_RUNS:-memorymesh-e2e/runs}
    exec ssh -o BatchMode=yes "$HOST" "bash $(printf '%q' "$RUNS_DIR/$2/src/exploratory/run.sh") $(printf '%q ' "$@")" ;;
esac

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
  exploratory/run.sh "$@"
'
git bundle create - HEAD 2>/dev/null \
  | ssh -o BatchMode=yes "$HOST" "bash -c $(printf '%q' "$REMOTE") e2e-remote $(printf '%q ' "$DIR" "$SHA" "$@")"
