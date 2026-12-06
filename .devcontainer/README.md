# CasePal sandbox (devcontainer)

A container for running Claude Code without permission prompts. The container limits what that can reach:

- **Network:** outbound traffic is limited to an allowlist in `init-firewall.sh`. It covers Claude, GitHub, npm, PyPI, VS Code's extension service, and the three public legal sources (GII, NeuRIS, Open Legal Data). Everything else is rejected, including Azure and Entra ID, and IPv6 is off.
- **Secrets:** the local stack's `.env` is hidden behind an empty, read-only file, and no Azure or GitHub credentials are passed in.
- **Files:** only this repository is mounted, at `/workspace`. The Python environment, `node_modules`, Claude's config and caches live in Docker volumes, so the WSL `.venv` and `node_modules` stay untouched.
- **Root:** the `node` user can run only `init-firewall.sh` and `init-volumes.sh` as root.

## Use

1. Start Docker Desktop, with WSL integration turned on for Ubuntu.
2. In VS Code, open the repository from WSL and choose **Dev Containers: Reopen in Container**. The first build takes a few minutes. On every start, the firewall comes up first, then `uv sync` and `pnpm install` run through it.
3. In the container's terminal, run `claude-yolo`. Before starting Claude with `--dangerously-skip-permissions`, it checks that:
   - it runs inside the container, under `/workspace`;
   - the firewall blocks `example.com`;
   - `.env` is empty.

   If any check fails, Claude doesn't start. The first time, Claude asks you to sign in. The sign-in is kept in the container's own volume.

## What it does not protect

- The repository is mounted read-write, including `.git`. An agent can change or delete files and rewrite local history. Commit or push what you want to keep before a long run.
- If you run `gh auth login` inside the container, the agent can push to GitHub with your account.
- Allowed hosts are reachable in full. GitHub in particular is a way for data to leave. The repository contains only synthetic data (CLAUDE.md), so keep it that way.
- Addresses of the allowed hosts are looked up when the firewall starts. If an install later fails with "connection refused", run `sudo /usr/local/bin/init-firewall.sh` again.

## Not in the container

- **Docker:** there is no Docker socket, so `docker compose` and the Postgres tests (`-m pg`) don't run here. CI runs the Postgres tests.
- **Azure CLI and Bicep:** run `az bicep build` and `lint` in WSL or rely on CI. The `infra` job builds and lints the Bicep templates.
