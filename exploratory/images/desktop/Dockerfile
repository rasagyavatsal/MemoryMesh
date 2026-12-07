# Linux machine with the official Claude Desktop beta on a virtual screen, driven through accessibility.
# /home/tester is a saved Docker volume (the signed-in profile), so everything the tests need
# lives outside it.
FROM ubuntu:26.04

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates curl gnupg git python3 python3-venv sqlite3 procps psmisc jq \
      xvfb openbox x11vnc xdotool x11-utils imagemagick fonts-dejavu fonts-noto-color-emoji \
      dbus dbus-x11 at-spi2-core python3-pyatspi gir1.2-atspi-2.0 python3-dogtail \
      gnome-keyring libsecret-tools xdg-utils \
 && rm -rf /var/lib/apt/lists/*

# Anthropic's apt repository, as https://code.claude.com/docs/en/desktop-linux describes,
# refusing a key with any other fingerprint.
RUN curl -fsSLo /usr/share/keyrings/claude-desktop-archive-keyring.asc https://downloads.claude.ai/claude-desktop/key.asc \
 && test "$(gpg --show-keys --with-colons /usr/share/keyrings/claude-desktop-archive-keyring.asc | awk -F: '/^fpr/ {print $10}' | sort -u)" = 31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE \
 && echo "deb [arch=amd64,arm64 signed-by=/usr/share/keyrings/claude-desktop-archive-keyring.asc] https://downloads.claude.ai/claude-desktop/apt/stable stable main" \
      > /etc/apt/sources.list.d/claude-desktop.list

RUN curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin UV_NO_MODIFY_PATH=1 sh

# Test harness; it needs the system's pyatspi, so it sees system packages.
RUN uv venv --system-site-packages --python /usr/bin/python3 /opt/e2e-venv \
 && uv pip install --python /opt/e2e-venv "pytest>=8" "mcp>=2.3" \
 && /opt/e2e-venv/bin/python -c "import pyatspi"

RUN userdel -r ubuntu 2>/dev/null || true \
 && useradd -m -u 1000 -s /bin/bash tester
# Changing REFRESH (run.sh passes today's date) picks up the current Claude Desktop release.
ARG REFRESH=unset
RUN echo "refresh $REFRESH" && apt-get update \
 && apt-get install -y --no-install-recommends claude-desktop \
 && rm -rf /var/lib/apt/lists/* \
 && dpkg-query -W claude-desktop

COPY start.sh /usr/local/bin/mm-desktop-start
RUN chmod 755 /usr/local/bin/mm-desktop-start

USER tester
WORKDIR /home/tester
ENV PATH=/home/tester/.local/bin:$PATH \
    DISPLAY=:99 \
    NO_AT_BRIDGE=0 \
    GTK_MODULES=gail:atk-bridge \
    ACCESSIBILITY_ENABLED=1 \
    DESKTOP_FLAGS=--no-sandbox
# Chromium's own sandbox can't create namespaces in an unprivileged container; the container
# is the sandbox here, and the app is otherwise the stock package.
ENTRYPOINT ["/usr/local/bin/mm-desktop-start"]
