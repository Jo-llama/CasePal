#!/usr/bin/env bash
# Outbound allowlist for the CasePal sandbox. Runs as root on every container start
# (postStartCommand). Everything not listed is rejected, including Azure and Entra ID: the
# sandbox has no cloud credentials and needs no cloud access.
#
# Addresses are resolved when the script runs. CDN-hosted registries (npm, PyPI) can move to
# new addresses; if an install fails with "connection refused", run the script again:
#   sudo /usr/local/bin/init-firewall.sh
set -euo pipefail
IFS=$'\n\t'

DOMAINS=(
  # Claude Code
  api.anthropic.com claude.ai console.anthropic.com platform.claude.com
  statsig.anthropic.com statsig.com sentry.io
  # Package registries and tool downloads (uv fetches Python from GitHub releases)
  registry.npmjs.org pypi.org files.pythonhosted.org
  objects.githubusercontent.com release-assets.githubusercontent.com
  raw.githubusercontent.com codeload.github.com
  # VS Code server and extensions
  marketplace.visualstudio.com vscode.blob.core.windows.net update.code.visualstudio.com
  # Public legal sources (live contract checks, ingestion)
  www.gesetze-im-internet.de testphase.rechtsinformationen.bund.de de.openlegaldata.io
)

# Keep Docker's embedded DNS (127.0.0.11) working across the flush.
DOCKER_DNS_RULES=$(iptables-save -t nat | grep "127\.0\.0\.11" || true)

iptables -F
iptables -X
iptables -t nat -F
iptables -t nat -X
iptables -t mangle -F
iptables -t mangle -X
ipset destroy allowed-domains 2>/dev/null || true

if [ -n "$DOCKER_DNS_RULES" ]; then
  iptables -t nat -N DOCKER_OUTPUT 2>/dev/null || true
  iptables -t nat -N DOCKER_POSTROUTING 2>/dev/null || true
  while read -r rule; do
    [ -n "$rule" ] && eval "iptables -t nat $rule"
  done <<< "$DOCKER_DNS_RULES"
fi

# DNS, loopback, and replies to connections we opened.
iptables -A OUTPUT -p udp --dport 53 -j ACCEPT
iptables -A INPUT -p udp --sport 53 -j ACCEPT
iptables -A OUTPUT -p tcp --dport 53 -j ACCEPT
iptables -A INPUT -p tcp --sport 53 -j ACCEPT
iptables -A INPUT -i lo -j ACCEPT
iptables -A OUTPUT -o lo -j ACCEPT

ipset create allowed-domains hash:net

echo "GitHub address ranges"
meta=$(curl -fsS --max-time 20 https://api.github.com/meta)
if ! echo "$meta" | jq -e '.web and .api and .git' >/dev/null; then
  echo "ERROR: unexpected answer from api.github.com/meta" >&2
  exit 1
fi
while read -r cidr; do
  [[ "$cidr" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}/[0-9]{1,2}$ ]] || continue  # IPv4 only
  ipset add allowed-domains "$cidr" -exist
done < <(echo "$meta" | jq -r '(.web + .api + .git)[]' | aggregate -q)

for domain in "${DOMAINS[@]}"; do
  ips=$(dig +short A "$domain" | grep -E '^[0-9]{1,3}(\.[0-9]{1,3}){3}$' || true)
  if [ -z "$ips" ]; then
    echo "WARNING: $domain did not resolve; it stays blocked" >&2
    continue
  fi
  while read -r ip; do
    ipset add allowed-domains "$ip" -exist
  done <<< "$ips"
done

# The host network, for the VS Code server and port forwarding.
host_ip=$(ip route | awk '/default/ {print $3; exit}')
if [ -z "$host_ip" ]; then
  echo "ERROR: no default route, cannot find the host network" >&2
  exit 1
fi
host_net=$(echo "$host_ip" | sed -E 's/\.[0-9]+$/.0\/24/')
iptables -A INPUT -s "$host_net" -j ACCEPT
iptables -A OUTPUT -d "$host_net" -j ACCEPT

iptables -P INPUT DROP
iptables -P FORWARD DROP
iptables -P OUTPUT DROP
iptables -A INPUT -m state --state ESTABLISHED,RELATED -j ACCEPT
iptables -A OUTPUT -m state --state ESTABLISHED,RELATED -j ACCEPT
iptables -A OUTPUT -m set --match-set allowed-domains dst -j ACCEPT
iptables -A OUTPUT -j REJECT --reject-with icmp-admin-prohibited  # fail fast, not by timeout

# No IPv6 at all: the allowlist is IPv4 only.
ip6tables -P INPUT DROP 2>/dev/null || true
ip6tables -P OUTPUT DROP 2>/dev/null || true
ip6tables -P FORWARD DROP 2>/dev/null || true

echo "Verifying"
if curl -fsS --max-time 5 https://example.com >/dev/null 2>&1; then
  echo "ERROR: example.com is reachable, the firewall is not working" >&2
  exit 1
fi
if ! curl -fsS --max-time 10 https://api.github.com/zen >/dev/null; then
  echo "ERROR: api.github.com is not reachable" >&2
  exit 1
fi
echo "Firewall active: outbound traffic limited to the allowlist"
