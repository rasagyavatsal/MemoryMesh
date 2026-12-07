#!/usr/bin/env bash
# Registers this Linux machine as MemoryMesh's self-hosted GitHub Actions runner, labelled "pavilion".
# Usage, on the test server: RUNNER_TOKEN=<registration token> exploratory/setup-runner.sh
# (get a token with: gh api -X POST repos/rasagyavatsal/MemoryMesh/actions/runners/registration-token --jq .token)
set -euo pipefail
[ "$(uname -s)" = Linux ] || { echo "run this on the Linux test server" >&2; exit 2; }
: "${RUNNER_TOKEN:?set RUNNER_TOKEN to a registration token}"
DIR=${RUNNER_DIR:-$HOME/actions-runner}
URL=https://github.com/rasagyavatsal/MemoryMesh

version=$(curl -fsSL https://api.github.com/repos/actions/runner/releases/latest \
  | python3 -c 'import json, sys; print(json.load(sys.stdin)["tag_name"].lstrip("v"))')
mkdir -p "$DIR"
cd "$DIR"
if [ ! -x ./config.sh ]; then
  curl -fsSLo runner.tgz "https://github.com/actions/runner/releases/download/v$version/actions-runner-linux-x64-$version.tar.gz"
  tar xzf runner.tgz
  rm runner.tgz
fi
./config.sh --unattended --replace --url "$URL" --token "$RUNNER_TOKEN" \
  --name pavilion --labels pavilion --work _work
echo
echo "Registered. To run it as a service (needs sudo), run:"
echo "  cd $DIR && sudo ./svc.sh install $USER && sudo ./svc.sh start"
