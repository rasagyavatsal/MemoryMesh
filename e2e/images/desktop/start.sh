#!/usr/bin/env bash
# Starts a virtual desktop session for Claude Desktop inside the container.
#   setup  - virtual screen + VNC so a person can sign in and allow MemoryMesh's tools
#   test   - run the Desktop app tests against the saved profile, with empty MemoryMesh memory
#   shell  - the same session, then a shell or the given command (for debugging)
set -euo pipefail
MODE=${1:-test}
shift || true
ART=/artifacts
mkdir -p "$ART"

# Virtual screen and a light window manager.
rm -f /tmp/.X99-lock
Xvfb :99 -screen 0 1440x900x24 -nolisten tcp >"$ART/xvfb.log" 2>&1 &
for _ in $(seq 50); do [ -S /tmp/.X11-unix/X99 ] && break; sleep 0.2; done
openbox >"$ART/openbox.log" 2>&1 &

# Session bus, an unlocked keyring (Claude Desktop keeps its sign-in there) and the accessibility bus.
eval "$(dbus-launch --sh-syntax)"
export DBUS_SESSION_BUS_ADDRESS
mkdir -p ~/.local/share/keyrings
eval "$(printf '%s' "${KEYRING_PASSWORD:-memorymesh-e2e}" | gnome-keyring-daemon --unlock --components=secrets,pkcs11 --daemonize)"
export GNOME_KEYRING_CONTROL SSH_AUTH_SOCK 2>/dev/null || true
/usr/libexec/at-spi-bus-launcher --launch-immediately >"$ART/at-spi.log" 2>&1 &
sleep 1
dbus-send --session --dest=org.a11y.Bus /org/a11y/bus org.freedesktop.DBus.Properties.Set \
  string:org.a11y.Status string:IsEnabled variant:boolean:true || true

# MemoryMesh from the exact commit under test, configured the way users set it up.
install_memorymesh() {
  rm -rf ~/mm-src && cp -r /src ~/mm-src
  uv tool install --force --python /usr/bin/python3 ~/mm-src >"$ART/uv-tool-install.log" 2>&1
  mkdir -p ~/.config/Claude
  # Exits 1 when a step "needs you": once Claude Desktop has made ~/.claude, the installer also
  # sets up Claude Code, whose `claude` command this machine doesn't have. Only Desktop matters here.
  memorymesh install --yes >"$ART/memorymesh-install.log" 2>&1 || true
  cp ~/.config/Claude/claude_desktop_config.json "$ART/" 2>/dev/null || true
  if ! grep -q '"memorymesh"' ~/.config/Claude/claude_desktop_config.json 2>/dev/null; then
    echo "e2e: memorymesh install did not set up Claude Desktop; see memorymesh-install.log" >&2
    exit 1
  fi
}

launch_app() {
  # shellcheck disable=SC2086
  claude-desktop --force-renderer-accessibility ${DESKTOP_FLAGS:-} >>"$ART/claude-desktop.log" 2>&1
}

case "$MODE" in
  setup)
    install_memorymesh
    pw=$(head -c 12 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 8)
    mkdir -p ~/.vnc && x11vnc -storepasswd "$pw" ~/.vnc/passwd >/dev/null 2>&1
    x11vnc -display :99 -forever -shared -rfbauth ~/.vnc/passwd -rfbport 5900 >"$ART/x11vnc.log" 2>&1 &
    echo "VNC password: $pw"
    echo "Claude Desktop is starting. Sign in, then in a chat ask it to use MemoryMesh and choose 'Always allow'."
    while true; do launch_app || true; echo "Claude Desktop exited; restarting it in 3 s (stop the container to finish)."; sleep 3; done
    ;;
  test)
    install_memorymesh
    if [ -d ~/.memorymesh ]; then mv ~/.memorymesh "$ART/previous-memorymesh"; fi
    rc=0
    cd /src/e2e
    /opt/e2e-venv/bin/python -m pytest -c /src/e2e/pytest.ini -m desktop_app \
      --junitxml="$ART/junit.xml" "$@" || rc=$?
    cp -r ~/.config/Claude/logs "$ART/desktop-logs" 2>/dev/null || true
    [ -f ~/.memorymesh/memory.db ] && sqlite3 ~/.memorymesh/memory.db ".backup '$ART/memory.db'" || true
    exit $rc
    ;;
  shell)
    install_memorymesh
    exec "${@:-bash}"
    ;;
  *) echo "unknown mode $MODE" >&2; exit 2 ;;
esac
