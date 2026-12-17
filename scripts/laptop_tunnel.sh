#!/usr/bin/env bash
# Generic SSH port-forwarding tunnel template for xBrain MCP clients.
# Usage:
#   XBRAIN_SSH_HOST=my-server scripts/laptop_tunnel.sh
# Optional env vars:
#   XBRAIN_SSH_FALLBACK_HOST  Secondary SSH host alias if primary fails
#   XBRAIN_LOCAL_PORT         Local listen port (default: 18765)
#   XBRAIN_REMOTE_PORT        Remote xBrain server port (default: 8765)
set -euo pipefail

PRIMARY_HOST="${XBRAIN_SSH_HOST:-}"
FALLBACK_HOST="${XBRAIN_SSH_FALLBACK_HOST:-}"
LOCAL_PORT="${XBRAIN_LOCAL_PORT:-18765}"
REMOTE_PORT="${XBRAIN_REMOTE_PORT:-8765}"

if [[ -z "$PRIMARY_HOST" ]]; then
  echo "Usage: XBRAIN_SSH_HOST=<ssh-host-alias> $0" >&2
  exit 2
fi

SSH_OPTS=(
  -NT
  -o ExitOnForwardFailure=yes
  -o ServerAliveInterval=30
  -o ServerAliveCountMax=3
  -o ConnectTimeout=10
  -L "127.0.0.1:${LOCAL_PORT}:127.0.0.1:${REMOTE_PORT}"
)

while true; do
  /usr/bin/ssh "${SSH_OPTS[@]}" "$PRIMARY_HOST" || true
  if [[ -n "$FALLBACK_HOST" ]]; then
    sleep 2
    /usr/bin/ssh "${SSH_OPTS[@]}" "$FALLBACK_HOST" || true
  fi
  sleep 5
done
