#!/usr/bin/env bash
# Docker creates volumes mounted inside the workspace bind mount as root; hand exactly these
# paths to the node user. Takes no arguments, so sudo cannot be pointed anywhere else.
set -euo pipefail
for dir in /workspace/node_modules /workspace/apps/intake-web/node_modules \
           /workspace/apps/staff-web/node_modules; do
  if [ -d "$dir" ] && [ ! -L "$dir" ]; then
    chown node:node "$dir"
  fi
done
