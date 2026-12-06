# CasePal sandbox for Claude Code without permission prompts. The firewall (init-firewall.sh)
# limits network access to an allowlist; see .devcontainer/README.md.
ARG UV_VERSION=0.11.29
FROM ghcr.io/astral-sh/uv:${UV_VERSION} AS uv

FROM node:22-bookworm

ARG PNPM_VERSION=12.23.0
ARG CLAUDE_CODE_VERSION=latest
ARG TZ=Europe/Berlin
ENV TZ="$TZ"

RUN apt-get update && apt-get install -y --no-install-recommends \
      aggregate ca-certificates curl dnsutils git gnupg iproute2 ipset iptables jq less \
      procps sudo unzip \
    && curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
      -o /usr/share/keyrings/githubcli-archive-keyring.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
      > /etc/apt/sources.list.d/github-cli.list \
    && apt-get update && apt-get install -y --no-install-recommends gh \
    && rm -rf /var/lib/apt/lists/*

COPY --from=uv /uv /uvx /usr/local/bin/

# The firewall and the volume owners are the only things the node user may run as root.
COPY init-firewall.sh /usr/local/bin/init-firewall.sh
COPY init-volumes.sh /usr/local/bin/init-volumes.sh
COPY claude-yolo.sh /usr/local/bin/claude-yolo
RUN chmod 755 /usr/local/bin/init-firewall.sh /usr/local/bin/init-volumes.sh /usr/local/bin/claude-yolo \
    && printf '%s\n' \
      "node ALL=(root) NOPASSWD: /usr/local/bin/init-firewall.sh" \
      "node ALL=(root) NOPASSWD: /usr/local/bin/init-volumes.sh" \
      > /etc/sudoers.d/node-sandbox \
    && chmod 0440 /etc/sudoers.d/node-sandbox

RUN corepack enable && npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}"

# Volumes for Claude's config, the Python environment and caches (see devcontainer.json).
RUN mkdir -p /home/node/.claude /home/node/.venv-casepal /home/node/.cache /workspace \
    && chown -R node:node /home/node /workspace

USER node
ENV UV_PYTHON_PREFERENCE=only-managed \
    UV_PROJECT_ENVIRONMENT=/home/node/.venv-casepal \
    UV_LINK_MODE=copy \
    PATH=/home/node/.local/bin:$PATH
RUN uv python install 3.12 && corepack prepare "pnpm@${PNPM_VERSION}" --activate
