#!/usr/bin/env bash
# Runs the MemoryMesh end-to-end suite in throwaway Docker containers on the Linux test server.
# Usage: e2e/run.sh build | code [pytest args] | desktop [pytest args] | all | desktop-setup | token
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/.." && pwd)
ENV_FILE=${MEMORYMESH_E2E_ENV:-$HOME/.config/memorymesh-e2e/env}
RUNS=${MEMORYMESH_E2E_RUNS:-$HOME/memorymesh-e2e/runs}
CODE_IMAGE=memorymesh-e2e-code
DESKTOP_IMAGE=memorymesh-e2e-desktop
PROFILE=memorymesh-e2e-desktop-profile
CURATOR_MODEL=${MEMORYMESH_CURATOR_MODEL:-haiku}
MODEL=${E2E_MODEL:-haiku}

die() { echo "e2e: $*" >&2; exit 2; }

[ "$(uname -s)" = Linux ] || die "this suite only runs on the Linux test server, never on a Mac."
command -v docker >/dev/null || die "Docker is not installed."

need_token() {
  [ -f "$ENV_FILE" ] || die "no token file at $ENV_FILE; run: e2e/run.sh token"
  [ "$(stat -c %a "$ENV_FILE")" = 600 ] || die "$ENV_FILE must be chmod 600."
  grep -q '^CLAUDE_CODE_OAUTH_TOKEN=.' "$ENV_FILE" || die "$ENV_FILE has no CLAUDE_CODE_OAUTH_TOKEN line."
}

build() {
  local which=${1:-all}
  if [ "$which" = all ] || [ "$which" = code ]; then
    docker build --pull --build-arg REFRESH="$(date +%F)" -t "$CODE_IMAGE" "$HERE/images/code"
  fi
  if [ "$which" = all ] || [ "$which" = desktop ]; then
    docker build --pull --build-arg REFRESH="$(date +%F)" -t "$DESKTOP_IMAGE" "$HERE/images/desktop"
  fi
}

# Export the exact commit being tested into a new run folder.
new_run() {
  if [ -n "$(git -C "$REPO" status --porcelain --untracked-files=no)" ] && [ "${E2E_ALLOW_DIRTY:-}" != 1 ]; then
    die "the checkout has uncommitted changes; the suite tests commits (set E2E_ALLOW_DIRTY=1 to test HEAD anyway)."
  fi
  STAMP=$(date +%Y%m%d-%H%M%S)
  RUN="$RUNS/$STAMP"
  mkdir -p "$RUN/src" "$RUN/artifacts"
  SHA=$(git -C "$REPO" rev-parse HEAD)
  git -C "$REPO" archive "$SHA" | tar -x -C "$RUN/src"
  echo "$SHA" > "$RUN/commit"
  [ -n "${GITHUB_OUTPUT:-}" ] && echo "run_dir=$RUN" >> "$GITHUB_OUTPUT"
  echo "e2e: testing $SHA; results in $RUN"
}

# The token must never end up in saved logs. Look for it without printing it.
scrub() {
  local tok
  tok=$(sed -n 's/^CLAUDE_CODE_OAUTH_TOKEN=//p' "$ENV_FILE" | head -1)
  [ -n "$tok" ] || return 0
  local hits
  hits=$(grep -rlF -- "$tok" "$RUN" 2>/dev/null || true)
  if [ -n "$hits" ]; then
    echo "e2e: the sign-in token showed up in these files, so they were deleted:" >&2
    echo "$hits" >&2
    echo "$hits" | xargs -r rm -f
    return 1
  fi
}

run_code() {
  need_token
  mkdir -p "$RUN/artifacts/code"
  docker run --rm --init --name "mm-e2e-code-$STAMP" \
    --env-file "$ENV_FILE" \
    -e E2E_IN_CONTAINER=1 -e PYTHONDONTWRITEBYTECODE=1 -e E2E_MODEL="$MODEL" -e MEMORYMESH_CURATOR_MODEL="$CURATOR_MODEL" \
    -v "$RUN/src:/src:ro" -v "$RUN/artifacts/code:/artifacts" \
    --memory 6g --cpus 6 \
    "$CODE_IMAGE" bash -c 'claude --version > /artifacts/claude-version.txt; cd /src/e2e &&
      exec /home/tester/e2e-venv/bin/python -m pytest -c /src/e2e/pytest.ini -m "not desktop_app" \
        --junitxml=/artifacts/junit.xml "$@"' _ "$@"
}

cmd=${1:-}
[ $# -gt 0 ] && shift
case "$cmd" in
  build) build "${1:-all}" ;;
  code)
    new_run; rc=0; run_code "$@" || rc=$?; scrub || rc=1
    echo "e2e: Claude Code suite exit $rc; results in $RUN"; exit $rc ;;
  *) die "usage: e2e/run.sh build | code | desktop | all | desktop-setup | token" ;;
esac
