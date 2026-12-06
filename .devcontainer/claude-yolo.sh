#!/usr/bin/env bash
# Starts Claude Code without permission prompts, but only inside this sandbox and only while
# the firewall is working. Checked live on every start: firewall rules do not survive a
# container restart, and the start hook can fail without anyone noticing.
set -euo pipefail

here=$(pwd -P)
if [ ! -f /.dockerenv ]; then
  echo "claude-yolo: run this inside the CasePal devcontainer" >&2
  exit 1
fi
if [ "$here" != /workspace ] && [[ "$here" != /workspace/* ]]; then
  echo "claude-yolo: run this under /workspace" >&2
  exit 1
fi
if curl -fsS --max-time 5 https://example.com >/dev/null 2>&1; then
  echo "claude-yolo: the firewall is not active (example.com is reachable)." >&2
  echo "Run: sudo /usr/local/bin/init-firewall.sh" >&2
  exit 1
fi
if [ -s /workspace/.env ]; then
  echo "claude-yolo: /workspace/.env is not empty; the secrets mount is missing" >&2
  exit 1
fi

exec claude --dangerously-skip-permissions "$@"
