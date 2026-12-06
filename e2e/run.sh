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
  [ -f "$ENV_FILE" ] || return 0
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

tailscale_ip() {
  local ip
  ip=$(tailscale ip -4 2>/dev/null | head -1 || true)
  [ -n "$ip" ] || die "could not find this machine's Tailscale address; VNC is only ever offered on it."
  echo "$ip"
}

# One-time (or occasional) sign-in: Claude Desktop on a virtual screen, reachable by VNC over Tailscale only.
desktop_setup() {
  local action=${1:-start}
  if [ "$action" = stop ]; then
    docker stop mm-e2e-desktop-setup >/dev/null && echo "e2e: setup container stopped; the profile is saved."
    return
  fi
  local ip; ip=$(tailscale_ip)
  STAMP=setup-$(date +%Y%m%d-%H%M%S); RUN="$RUNS/$STAMP"
  mkdir -p "$RUN/src" "$RUN/artifacts"
  git -C "$REPO" archive HEAD | tar -x -C "$RUN/src"
  docker rm -f mm-e2e-desktop-setup >/dev/null 2>&1 || true
  docker run -d --init --name mm-e2e-desktop-setup \
    -v "$PROFILE:/home/tester" -v "$RUN/src:/src:ro" -v "$RUN/artifacts:/artifacts" \
    -e DESKTOP_FLAGS="${DESKTOP_FLAGS:---no-sandbox}" \
    -p "$ip:5900:5900" --shm-size 2g \
    "$DESKTOP_IMAGE" setup >/dev/null
  for _ in $(seq 60); do
    docker logs mm-e2e-desktop-setup 2>&1 | grep -q "VNC password" && break; sleep 1
  done
  echo "e2e: open vnc://$ip:5900 (from a device on your Tailscale network)"
  docker logs mm-e2e-desktop-setup 2>&1 | grep "VNC password" || die "the setup container did not start; see $RUN/artifacts"
  echo "e2e: when you're done, run: e2e/run.sh desktop-setup stop"
}

run_desktop() {
  docker volume inspect "$PROFILE" >/dev/null 2>&1 \
    || die "no saved Claude Desktop profile yet; run e2e/run.sh desktop-setup and sign in first."
  docker ps --format '{{.Names}}' | grep -qx mm-e2e-desktop-setup \
    && die "the setup container is still running; stop it first: e2e/run.sh desktop-setup stop"
  mkdir -p "$RUN/artifacts/desktop"
  docker run --rm --init --name "mm-e2e-desktop-$STAMP" \
    -e E2E_IN_CONTAINER=1 -e PYTHONDONTWRITEBYTECODE=1 -e E2E_ARTIFACTS=/artifacts \
    -e DESKTOP_FLAGS="${DESKTOP_FLAGS:---no-sandbox}" \
    -v "$PROFILE:/home/tester" -v "$RUN/src:/src:ro" -v "$RUN/artifacts/desktop:/artifacts" \
    --shm-size 2g --memory 6g \
    "$DESKTOP_IMAGE" test "$@"
}

# Ask for a long-lived Claude Code token (`claude setup-token`) and save it without echoing it.
token() {
  mkdir -p "$(dirname "$ENV_FILE")"
  chmod 700 "$(dirname "$ENV_FILE")"
  echo "e2e: Claude Code will print a sign-in link; open it, approve, and it prints a token."
  docker run --rm -it "$CODE_IMAGE" claude setup-token || true
  local tok
  read -rsp "Paste the token here (it won't be shown): " tok; echo
  [ -n "$tok" ] || die "no token entered; nothing saved."
  ( umask 077; printf 'CLAUDE_CODE_OAUTH_TOKEN=%s\n' "$tok" > "$ENV_FILE" )
  chmod 600 "$ENV_FILE"
  echo "e2e: saved to $ENV_FILE (chmod 600)."
}

cmd=${1:-}
[ $# -gt 0 ] && shift
case "$cmd" in
  build) build "${1:-all}" ;;
  code)
    new_run; rc=0; run_code "$@" || rc=$?; scrub || rc=1
    echo "e2e: Claude Code suite exit $rc; results in $RUN"; exit $rc ;;
  desktop)
    new_run; rc=0; run_desktop "$@" || rc=$?; scrub || rc=1
    echo "e2e: Claude Desktop suite exit $rc; results in $RUN"; exit $rc ;;
  all)
    need_token; new_run; code_rc=0; desktop_rc=0
    run_code || code_rc=$?
    if docker volume inspect "$PROFILE" >/dev/null 2>&1; then
      run_desktop || desktop_rc=$?
    else
      echo "e2e: skipping the Desktop app tests: no signed-in profile yet (e2e/run.sh desktop-setup)."
    fi
    scrub || code_rc=1
    echo "e2e: Claude Code suite exit $code_rc, Claude Desktop suite exit $desktop_rc; results in $RUN"
    [ "$code_rc" = 0 ] && [ "$desktop_rc" = 0 ] ;;
  desktop-setup) desktop_setup "${1:-start}" ;;
  desktop-clean)
    # Delete chats the Desktop tests left in the account (only ones that start with a test prompt).
    docker volume inspect "$PROFILE" >/dev/null 2>&1 || die "no saved Claude Desktop profile yet."
    out=$(mktemp -d)
    docker run --rm --init -e E2E_IN_CONTAINER=1 -e E2E_ARTIFACTS=/artifacts \
      -e DESKTOP_FLAGS="${DESKTOP_FLAGS:---no-sandbox}" \
      -v "$PROFILE:/home/tester" -v "$REPO:/src:ro" -v "$out:/artifacts" --shm-size 2g --memory 6g \
      "$DESKTOP_IMAGE" shell /opt/e2e-venv/bin/python /src/e2e/tools/delete_test_chats.py ;;
  token) token ;;
  *) die "usage: e2e/run.sh build | code | desktop | all | desktop-setup | desktop-clean | token" ;;
esac
