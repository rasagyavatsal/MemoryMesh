# Throwaway Linux machine for the Claude Code end-to-end tests.
# Each run starts a new container from this image and deletes it afterwards.
FROM ubuntu:26.04

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates curl git python3 python3-venv sqlite3 procps psmisc jq \
 && rm -rf /var/lib/apt/lists/*

# Claude Code refuses some permission modes as root, and real users aren't root.
RUN userdel -r ubuntu 2>/dev/null || true \
 && useradd -m -u 1000 -s /bin/bash tester
USER tester
WORKDIR /home/tester
ENV PATH=/home/tester/.local/bin:$PATH \
    DISABLE_AUTOUPDATER=1

RUN curl -LsSf https://astral.sh/uv/install.sh | sh

# The test harness itself: pytest plus the MCP client library.
RUN uv venv --python 3.14 /home/tester/e2e-venv \
 && uv pip install --python /home/tester/e2e-venv "pytest>=8" "mcp>=2.3"

# Changing REFRESH (run.sh passes today's date) re-runs the native installer,
# so the tests use the current Claude Code release.
ARG REFRESH=unset
RUN echo "refresh $REFRESH" && curl -fsSL https://claude.ai/install.sh | bash \
 && claude --version
