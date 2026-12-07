#!/usr/bin/env bash
# Real-environment testing of MemoryMesh in throwaway Docker containers on the Linux test server.
# Exploratory runs (agents test freely, with the fixed e2e suite run inside them):
#   exploratory/run.sh start [hours] | box|exec|finding|verify|suite|list|stop|report <run> ...
#   (the playbook is .claude/skills/explore/SKILL.md)
# The fixed e2e suite on its own, and setup:
#   exploratory/run.sh build | code [pytest args] | desktop [pytest args] | all | desktop-setup | desktop-clean | token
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
SUITE_OPTS=()
EXPLORE_COMMANDS="start box exec finding verify suite list stop report"
EXPLORE_MAX_BOXES=${E2E_EXPLORE_MAX_BOXES:-3}
EXPLORE_EXEC_TIMEOUT=${E2E_EXPLORE_EXEC_TIMEOUT:-1800}
EXPLORE_VERIFY_TIMEOUT=${E2E_EXPLORE_VERIFY_TIMEOUT:-1800}
EXPLORE_PATH=/src/exploratory:/home/tester/e2e-venv/bin:/home/tester/.local/bin:/usr/local/bin:/usr/bin:/bin

die() { echo "e2e: $*" >&2; exit 2; }

[ "$(uname -s)" = Linux ] || die "this suite only runs on the Linux test server, never on a Mac."
command -v docker >/dev/null || die "Docker is not installed."

need_token() {
  [ -f "$ENV_FILE" ] || die "no token file at $ENV_FILE; run: exploratory/run.sh token"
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
  STAMP=${1:-}$(date +%Y%m%d-%H%M%S)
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
  docker run --rm --init --name "mm-e2e-code-$STAMP" "${SUITE_OPTS[@]}" \
    --env-file "$ENV_FILE" \
    -e E2E_IN_CONTAINER=1 -e PYTHONDONTWRITEBYTECODE=1 -e E2E_MODEL="$MODEL" -e MEMORYMESH_CURATOR_MODEL="$CURATOR_MODEL" \
    -v "$RUN/src:/src:ro" -v "$RUN/artifacts/code:/artifacts" \
    --memory 6g --cpus 6 \
    "$CODE_IMAGE" bash -c 'claude --version > /artifacts/claude-version.txt; cd /src/exploratory/e2e &&
      exec /home/tester/e2e-venv/bin/python -m pytest -c /src/exploratory/e2e/pytest.ini -m "not desktop_app" \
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
  echo "e2e: when you're done, run: exploratory/run.sh desktop-setup stop"
}

run_desktop() {
  docker volume inspect "$PROFILE" >/dev/null 2>&1 \
    || die "no saved Claude Desktop profile yet; run exploratory/run.sh desktop-setup and sign in first."
  docker ps --format '{{.Names}}' | grep -qx mm-e2e-desktop-setup \
    && die "the setup container is still running; stop it first: exploratory/run.sh desktop-setup stop"
  mkdir -p "$RUN/artifacts/desktop"
  docker run --rm --init --name "mm-e2e-desktop-$STAMP" "${SUITE_OPTS[@]}" \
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

# ---- Exploratory runs -------------------------------------------------------------------------
# A run is a time-limited sandbox: boxes (containers with MemoryMesh installed from one commit) that
# agents drive through `exec`, plus findings that only count once `verify` reproduces them in a
# fresh container. Every command and its output is logged in the run folder.

# Print standard input with the sign-in token blanked out, line by line.
redact() {
  TOK=$(sed -n 's/^CLAUDE_CODE_OAUTH_TOKEN=//p' "$ENV_FILE" 2>/dev/null | head -1) python3 -c '
import os, sys
tok = os.environ.pop("TOK", "").encode()
out = sys.stdout.buffer
for line in iter(sys.stdin.buffer.readline, b""):
    out.write(line.replace(tok, b"[token removed]") if tok else line)
    out.flush()
'
}

time_left() { echo $(( $(cat "$RUN/deadline") - $(date +%s) )); }

need_time() {
  [ "$(time_left)" -gt 60 ] || die "run $ID is past its time limit; only list, stop and report still work."
}

box_env() {
  printf '%s\n' --env-file "$ENV_FILE" -e E2E_IN_CONTAINER=1 -e PYTHONDONTWRITEBYTECODE=1 \
    -e E2E_MODEL="$MODEL" -e MEMORYMESH_CURATOR_MODEL="$CURATOR_MODEL" -e E2E_ARTIFACTS=/artifacts \
    -e PATH="$EXPLORE_PATH" --label "memorymesh-explore=$ID" --memory 3g --cpus 2
}

explore_start() {
  local hours=${1:-8}
  [[ $hours =~ ^[0-9]+$ ]] && [ "$hours" -ge 1 ] && [ "$hours" -le 12 ] || die "hours must be 1 to 12."
  need_token
  docker image inspect "$CODE_IMAGE" >/dev/null 2>&1 || die "no $CODE_IMAGE image yet; run: exploratory/run.sh build code"
  new_run explore-
  mkdir -p "$RUN/boxes" "$RUN/findings"
  echo $(( $(date +%s) + hours * 3600 )) > "$RUN/deadline"
  echo "e2e: exploratory run $STAMP is open for $hours hours; every box in it is removed when the time is up."
  echo "run=$STAMP"
}

explore_box() {
  local name=${1:-}
  [[ $name =~ ^[a-z0-9][a-z0-9-]{0,30}$ ]] || die "box names are lowercase letters, digits and dashes."
  need_time; need_token
  local c=mm-$ID-$name
  docker ps -a --format '{{.Names}}' | grep -qx "$c" && die "box $name already exists in this run."
  [ -e "$RUN/boxes/$name" ] && die "box $name was used earlier in this run; pick another name."
  local n; n=$(docker ps -q --filter "label=memorymesh-explore=$ID" | wc -l)
  [ "$n" -lt "$EXPLORE_MAX_BOXES" ] || die "this run already has $n containers (limit $EXPLORE_MAX_BOXES)."
  mkdir -p "$RUN/boxes/$name"
  local opts; mapfile -t opts < <(box_env)
  # The container's only process is a timer, so it stops (and --rm deletes it) at the deadline.
  docker run -d --rm --init --name "$c" "${opts[@]}" -e E2E_BOX_NAME="$name" \
    -v "$RUN/src:/src:ro" -v "$RUN/boxes/$name:/artifacts" \
    "$CODE_IMAGE" timeout --signal=KILL "$(time_left)" sleep infinity >/dev/null
  echo "e2e: box $name started; installing MemoryMesh into it."
  explore_exec "$name" box.py setup
}

explore_exec() {
  local name=${1:-}; [ $# -gt 0 ] && shift
  need_time
  local c=mm-$ID-$name
  docker ps --format '{{.Names}}' | grep -qx "$c" || die "box $name is not running in $ID (see: list)."
  [ $# -gt 0 ] || die "give a command, or - to read a bash script from standard input."
  local log=$RUN/boxes/$name/commands.log script=
  if [ "$1" = - ]; then
    script=$(mktemp); cat > "$script"; set -- bash -s
  fi
  { printf '\n=== %s $' "$(date -Is)"; printf ' %q' "$@"; echo
    if [ -n "$script" ]; then sed 's/^/| /' "$script"; fi; } >> "$log"
  local rc
  set +e
  timeout "$EXPLORE_EXEC_TIMEOUT" docker exec -i "$c" "$@" < "${script:-/dev/null}" 2>&1 | redact | tee -a "$log"
  rc=${PIPESTATUS[0]}
  set -e
  echo "=== exit $rc" >> "$log"
  [ -n "$script" ] && rm -f "$script"
  return "$rc"
}

explore_finding() {
  local id=${1:-}
  [[ $id =~ ^[a-z0-9][a-z0-9-]{0,40}$ ]] || die "finding ids are lowercase letters, digits and dashes."
  need_time
  local dir=$RUN/findings/$id tmp field
  tmp=$(mktemp); cat > "$tmp"
  for field in Title Expected Actual; do
    grep -q "^# $field: ." "$tmp" || { rm -f "$tmp"; die "the script needs a '# $field: ...' line."; }
  done
  rm -rf "$dir"; mkdir -p "$dir"
  mv "$tmp" "$dir/repro.sh"; chmod 644 "$dir/repro.sh"
  echo "e2e: saved finding $id (not verified yet)."
}

# Run a finding's script in brand-new containers: exit 1 means the bug showed, 0 means it didn't,
# anything else means the script itself is broken. Only this decides whether a finding counts.
explore_verify() {
  local id=${1:-} times=${2:-1}
  [[ $times =~ ^[1-5]$ ]] || die "verify runs a finding 1 to 5 times."
  need_time; need_token
  local dir=$RUN/findings/$id
  [ -f "$dir/repro.sh" ] || die "no finding $id in $ID."
  rm -f "$dir/verdict"
  local opts; mapfile -t opts < <(box_env)
  local hits=0 broken=0 i rc out
  for i in $(seq "$times"); do
    out=$dir/attempt-$i; rm -rf "$out"; mkdir -p "$out"
    set +e
    docker run --rm --init --name "mm-$ID-verify-$id-$i" "${opts[@]}" -e E2E_BOX_NAME="verify-$id" \
      -v "$RUN/src:/src:ro" -v "$out:/artifacts" -v "$dir/repro.sh:/repro.sh:ro" \
      "$CODE_IMAGE" timeout --signal=KILL "$EXPLORE_VERIFY_TIMEOUT" \
      bash -c 'box.py setup > /artifacts/setup.log 2>&1 || exit 99; bash /repro.sh' 2>&1 | redact > "$out/output.log"
    rc=${PIPESTATUS[0]}
    set -e
    echo "$rc" > "$out/exit"
    case $rc in 0) ;; 1) hits=$((hits + 1)) ;; *) broken=$((broken + 1)) ;; esac
    echo "e2e: attempt $i of $times exited $rc"
  done
  local verdict
  if [ "$broken" -gt 0 ]; then verdict=broken
  elif [ "$hits" = "$times" ]; then verdict=confirmed
  elif [ "$hits" -gt 0 ]; then verdict=flaky
  else verdict=not-reproduced; fi
  echo "$verdict ($hits of $times attempts showed the bug, $broken broke)" | tee "$dir/verdict"
}

# The fixed e2e suite, run on the run's commit inside the run. Its containers count toward the
# run's container limit, and its results land in the run folder and its report.
explore_suite() {
  local which=${1:-code}; [ $# -gt 0 ] && shift
  need_time
  local n; n=$(docker ps -q --filter "label=memorymesh-explore=$ID" | wc -l)
  [ "$n" -lt "$EXPLORE_MAX_BOXES" ] || die "this run already has $n containers (limit $EXPLORE_MAX_BOXES)."
  SUITE_OPTS=(--label "memorymesh-explore=$ID")
  STAMP=$ID-suite
  local rc=0
  case $which in
    code) run_code "$@" || rc=$? ;;
    desktop) run_desktop "$@" || rc=$? ;;
    all) need_token; run_code || rc=$?
         if docker volume inspect "$PROFILE" >/dev/null 2>&1; then run_desktop || rc=$?; fi ;;
    *) die "suite runs code, desktop or all." ;;
  esac
  scrub || rc=1
  echo "e2e: fixed suite ($which) exit $rc; results in $RUN/artifacts"
  return "$rc"
}

# One line per suite part: how many tests ran and which failed (from pytest's junit file).
suite_summary() {
  local part
  for part in code desktop; do
    [ -f "$RUN/artifacts/$part/junit.xml" ] || continue
    python3 - "$RUN/artifacts/$part/junit.xml" "$part" <<'PY'
import sys, xml.etree.ElementTree as ET
root = ET.parse(sys.argv[1]).getroot()
cases = list(root.iter("testcase"))
bad = [f"{c.get('classname')}.{c.get('name')}" for c in cases if c.find("failure") is not None or c.find("error") is not None]
skipped = sum(1 for c in cases if c.find("skipped") is not None)
line = f"Fixed e2e suite ({sys.argv[2]}): {len(cases)} tests, {len(bad)} failed, {skipped} skipped."
print(line + (" Failed: " + ", ".join(bad) + "." if bad else ""))
PY
  done
}

field() { sed -n "s/^# $1: //p" "$2" | head -1; }

explore_list() {
  local left; left=$(time_left)
  echo "run $ID, commit $(cat "$RUN/commit"), $([ "$left" -gt 0 ] && echo "$((left / 60)) minutes left" || echo "time is up")"
  suite_summary
  docker ps --filter "label=memorymesh-explore=$ID" --format 'running: {{.Names}} ({{.Status}})'
  local d
  for d in "$RUN"/findings/*/; do
    [ -f "$d/repro.sh" ] || continue
    echo "finding $(basename "$d"): $(cat "$d/verdict" 2>/dev/null || echo "not verified") - $(field Title "$d/repro.sh")"
  done
}

explore_report() {
  local f=$RUN/report.md d b n
  {
    echo "# Exploratory run $ID"
    echo
    echo "Commit $(cat "$RUN/commit"). Verdicts come from \`verify\`, not from the agents."
    echo
    suite_summary | grep . || echo "The fixed e2e suite was not run in this run."
    for b in "$RUN"/boxes/*/; do
      [ -d "$b" ] || continue
      n=$(grep -c '^=== [0-9]' "$b/commands.log" 2>/dev/null || true)
      echo "Box $(basename "$b") ran ${n:-0} commands; see boxes/$(basename "$b")/commands.log."
    done
    for d in "$RUN"/findings/*/; do
      [ -f "$d/repro.sh" ] || continue
      echo
      echo "## $(field Title "$d/repro.sh")"
      echo
      echo "Finding $(basename "$d"): $(cat "$d/verdict" 2>/dev/null || echo "not verified")."
      echo "Expected: $(field Expected "$d/repro.sh")"
      echo "Actual: $(field Actual "$d/repro.sh")"
      echo "Reproduce with findings/$(basename "$d")/repro.sh."
    done
  } > "$f"
  cat "$f"
}

explore_stop() {
  local c
  for c in $(docker ps --filter "label=memorymesh-explore=$ID" --format '{{.Names}}'); do
    timeout 120 docker exec "$c" box.py wait >/dev/null 2>&1 || true
    docker rm -f "$c" >/dev/null 2>&1 || true
    echo "e2e: removed $c"
  done
  echo 0 > "$RUN/deadline"
  scrub || true
  explore_report
  echo "e2e: run $ID is closed; everything is in $RUN"
}

# Commands on an open run: exploratory/run.sh <command> <run> [args].
in_run() {
  local sub=$1; shift
  ID=${1:-}; [ $# -gt 0 ] && shift
  RUN=$RUNS/$ID
  [[ $ID =~ ^explore-[0-9]{8}-[0-9]{6}$ ]] && [ -d "$RUN/boxes" ] \
    || die "no exploratory run called '$ID'; usage: exploratory/run.sh $sub <run> ..."
  case $sub in
    box) explore_box "$@" ;;
    exec) explore_exec "$@" ;;
    finding) explore_finding "$@" ;;
    verify) explore_verify "$@" ;;
    suite) explore_suite "$@" ;;
    list) explore_list ;;
    stop) explore_stop ;;
    report) explore_report ;;
  esac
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
      echo "e2e: skipping the Desktop app tests: no signed-in profile yet (exploratory/run.sh desktop-setup)."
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
      "$DESKTOP_IMAGE" shell /opt/e2e-venv/bin/python /src/exploratory/tools/delete_test_chats.py ;;
  token) token ;;
  start) explore_start "$@" ;;
  box|exec|finding|verify|suite|list|stop|report) in_run "$cmd" "$@" ;;
  *) die "usage: exploratory/run.sh start | $EXPLORE_COMMANDS | build | code | desktop | all | desktop-setup | desktop-clean | token" ;;
esac
