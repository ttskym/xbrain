#!/usr/bin/env bash
set -euo pipefail

# Bare-metal server upgrade helper for xBrain (macOS / Linux).
# Usage:
#   bash scripts/upgrade_server.sh [--ref <tag|branch>] [--no-restart]
#
# Optional environment variables:
#   XBRAIN_LAUNCHD_LABEL     macOS launchd service label to kickstart after upgrade
#   XBRAIN_SYSTEMD_SERVICE   Linux systemd service name to restart after upgrade
#   SERVER_PORT              Health check port (default: 8765)

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "$REPO_ROOT"

TARGET_REF=""
DO_RESTART=1

while [[ $# -gt 0 ]]; do
  case "$1" in
    --ref)
      TARGET_REF="${2:-}"
      shift 2
      ;;
    --no-restart)
      DO_RESTART=0
      shift
      ;;
    -h|--help)
      sed -n '3,12p' "$0"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
  echo "Error: tracked local modifications detected. Commit or stash changes before upgrading." >&2
  git status --short --untracked-files=no >&2
  exit 1
fi

echo "==> Fetching latest tags and refs from origin..."
git fetch --tags --prune origin

if [[ -z "$TARGET_REF" ]]; then
  LATEST_TAG="$(git tag -l 'v*' --sort=-v:refname | head -n 1 || true)"
  if [[ -n "$LATEST_TAG" ]]; then
    TARGET_REF="$LATEST_TAG"
  else
    TARGET_REF="main"
  fi
fi

echo "==> Updating repository to ${TARGET_REF}..."
if git show-ref --verify --quiet "refs/tags/${TARGET_REF}"; then
  git checkout --detach "$TARGET_REF"
elif git show-ref --verify --quiet "refs/remotes/origin/${TARGET_REF}"; then
  git checkout "$TARGET_REF"
  git pull --ff-only origin "$TARGET_REF"
else
  git checkout "$TARGET_REF"
fi

if [[ -x ".venv/bin/pip" ]]; then
  echo "==> Updating Python virtual environment (.venv)..."
  .venv/bin/pip install -e .
else
  echo "Warning: .venv/bin/pip not found; skipping Python dependency update." >&2
fi

if [[ "$DO_RESTART" -eq 1 ]]; then
  if [[ -n "${XBRAIN_LAUNCHD_LABEL:-}" ]] && command -v launchctl >/dev/null 2>&1; then
    echo "==> Restarting launchd service (${XBRAIN_LAUNCHD_LABEL})..."
    launchctl kickstart -k "gui/$(id -u)/${XBRAIN_LAUNCHD_LABEL}"
  elif [[ -n "${XBRAIN_SYSTEMD_SERVICE:-}" ]] && command -v systemctl >/dev/null 2>&1; then
    echo "==> Restarting systemd service (${XBRAIN_SYSTEMD_SERVICE})..."
    if systemctl --user list-unit-files "${XBRAIN_SYSTEMD_SERVICE}" >/dev/null 2>&1; then
      systemctl --user restart "${XBRAIN_SYSTEMD_SERVICE}"
    else
      sudo systemctl restart "${XBRAIN_SYSTEMD_SERVICE}"
    fi
  else
    echo "==> Code updated. Please restart xbrain-server manually (or set XBRAIN_LAUNCHD_LABEL / XBRAIN_SYSTEMD_SERVICE)."
    exit 0
  fi

  PORT="${SERVER_PORT:-8765}"
  HEALTH_URL="http://127.0.0.1:${PORT}/health"
  echo "==> Waiting for health check at ${HEALTH_URL}..."
  for _ in $(seq 1 15); do
    if RESP="$(curl -fsS "$HEALTH_URL" 2>/dev/null)"; then
      echo "==> Server healthy: ${RESP}"
      exit 0
    fi
    sleep 1
  done
  echo "Error: server did not become healthy at ${HEALTH_URL} within 15s." >&2
  exit 1
fi
