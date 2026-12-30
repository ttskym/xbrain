#!/usr/bin/env bash
# Preview / install the launchd job that runs C3 sleep consolidation once a day (design §8, P2-4).
#
#   scripts/install_consolidation_launchd.sh                # no action given: same as --print
#   scripts/install_consolidation_launchd.sh --print        # print the plist --install would write; change nothing
#   scripts/install_consolidation_launchd.sh --install      # write ~/Library/LaunchAgents/<label>.plist and load it (idempotent)
#   scripts/install_consolidation_launchd.sh --status       # is the job loaded?
#   scripts/install_consolidation_launchd.sh --uninstall    # unload it and remove the plist
#
# The schedule comes from the policy file (consolidation.daily_at, default 04:17), found the same
# way the server finds it (POLICY_CONFIG_PATH in .env), and the database name from .env
# (DATABASE_URL) — no password ever reaches the plist, the log or the output. The job runs the CLI
# in `auto` mode with the repo's own interpreter:
#
#   <repo>/.venv/bin/python <repo>/scripts/consolidate_c3.py --mode auto --apply --db-name <db>
#
# so the LLM calls go through the server's internal endpoint and land in the usage ledger. Output
# goes to /tmp/xbrain-consolidation.log. The job does not touch the NAS and needs no network-volume
# permission. launchd runs a missed StartCalendarInterval on wake, so a sleeping Mac catches up.
#
# Options: --env FILE and --policy FILE (default: POLICY_CONFIG_PATH from the env file, resolved
# the same way the server does; falls back to the repo's own policy.yaml). XBRAIN_LAUNCHD_LABEL
# and XBRAIN_CONSOLIDATION_LOG override the label and the log path.
#
# Enabling the daily run is a deliberate decision (design D3): nothing is installed unless asked.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="$REPO_ROOT/.venv/bin/python"
CLI="$REPO_ROOT/scripts/consolidate_c3.py"
LABEL="${XBRAIN_LAUNCHD_LABEL:-dev.xbrain.consolidation}"
LOG_FILE="${XBRAIN_CONSOLIDATION_LOG:-/tmp/xbrain-consolidation.log}"
ENV_FILE="$REPO_ROOT/.env"
POLICY_FILE=""  # resolved below: --policy wins, else POLICY_CONFIG_PATH from the env file
PLIST_FILE="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"
ACTION="print"

usage() {
  sed -n '2,24p' "${BASH_SOURCE[0]}" | sed -e 's/^# \{0,1\}//' -e '$d'
}

die() {
  echo "install_consolidation_launchd: $*" >&2
  exit 1
}

while [ $# -gt 0 ]; do
  case "$1" in
    --print|--install|--uninstall|--status) ACTION="${1#--}" ;;
    --env) ENV_FILE="${2:?--env needs a path}"; shift ;;
    --policy) POLICY_FILE="${2:?--policy needs a path}"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
  shift
done

# ---- schedule: read through the real policy parser (validation included), never by grepping YAML
if [ ! -x "$PY" ]; then
  die "$PY not found — create the virtualenv first"
fi
# ---- policy file: an explicit --policy wins; otherwise follow POLICY_CONFIG_PATH from the env
# file exactly like the server (resolve_config_path), so the job reads the same policy as the
# server instead of silently drifting to the repo's template copy
if [ -z "$POLICY_FILE" ]; then
  POLICY_FILE="$("$PY" - "$REPO_ROOT" "$ENV_FILE" <<'PYEOF'
import sys
from pathlib import Path

sys.path.insert(0, str(Path(sys.argv[1]) / "src"))
from xbrain.config import resolve_config_path

env: dict[str, str] = {}
p = Path(sys.argv[2])
if p.is_file():
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
configured = (env.get("POLICY_CONFIG_PATH") or "").strip() or "policy.yaml"
print(resolve_config_path(configured, "policy.yaml", cwd=Path(sys.argv[1])))
PYEOF
)" || die "failed to resolve the policy file from $ENV_FILE"
fi
DAILY_AT="$("$PY" - "$REPO_ROOT" "$POLICY_FILE" <<'PYEOF'
import sys
from pathlib import Path

sys.path.insert(0, str(Path(sys.argv[1]) / "src"))
from xbrain.policy import load_policy_config

print(load_policy_config(sys.argv[2]).consolidation.daily_at)
PYEOF
)"
if ! [[ "$DAILY_AT" =~ ^([01][0-9]|2[0-3]):([0-5][0-9])$ ]]; then
  die "consolidation.daily_at in $POLICY_FILE must be HH:MM (24h), got '$DAILY_AT'"
fi
HOUR=$((10#${BASH_REMATCH[1]}))
MINUTE=$((10#${BASH_REMATCH[2]}))

# ---- database name: the only thing that leaves .env — the DSN and its password are never echoed
DATABASE_URL_LINE="$(grep -E '^[[:space:]]*(export[[:space:]]+)?DATABASE_URL[[:space:]]*=' "$ENV_FILE" 2>/dev/null | tail -n 1 || true)"
DB_NAME="${DATABASE_URL_LINE#*=}"
DB_NAME="${DB_NAME%%\?*}"                                    # drop a query string
DB_NAME="${DB_NAME##*/}"                                     # keep the last path segment
DB_NAME="$(printf '%s' "$DB_NAME" | tr -d "\"'[:space:]")"    # and any quotes / blanks around it
if [ -z "$DB_NAME" ]; then
  die "DATABASE_URL is missing in $ENV_FILE — the launchd job needs the database name for --db-name"
fi

if printf '%s' "$REPO_ROOT$LABEL$LOG_FILE$DB_NAME" | grep -q '[&<>]'; then
  die "a path or the label contains '&', '<' or '>', which cannot go into a plist verbatim"
fi

PLIST_TMP="$(mktemp -t xbrain-consolidation)"
trap 'rm -f "$PLIST_TMP"' EXIT
cat > "$PLIST_TMP" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>Label</key>
	<string>$LABEL</string>
	<key>ProgramArguments</key>
	<array>
		<string>$PY</string>
		<string>$CLI</string>
		<string>--mode</string>
		<string>auto</string>
		<string>--apply</string>
		<string>--db-name</string>
		<string>$DB_NAME</string>
	</array>
	<key>WorkingDirectory</key>
	<string>$REPO_ROOT</string>
	<key>StartCalendarInterval</key>
	<dict>
		<key>Hour</key>
		<integer>$HOUR</integer>
		<key>Minute</key>
		<integer>$MINUTE</integer>
	</dict>
	<key>StandardOutPath</key>
	<string>$LOG_FILE</string>
	<key>StandardErrorPath</key>
	<string>$LOG_FILE</string>
	<key>EnvironmentVariables</key>
	<dict>
		<key>MEM0_TELEMETRY</key>
		<string>false</string>
		<key>PYTHONUNBUFFERED</key>
		<string>1</string>
	</dict>
</dict>
</plist>
EOF
plutil -lint "$PLIST_TMP" >/dev/null || die "the generated plist does not validate"

is_loaded() {
  launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1
}

case "$ACTION" in
  print)
    cat "$PLIST_TMP"
    ;;
  status)
    if is_loaded; then
      echo "$LABEL: loaded ($DOMAIN)"
      launchctl print "$DOMAIN/$LABEL" | grep -E '^[[:space:]]*(state|last exit code|runs|program) =' || true
    else
      echo "$LABEL: not loaded ($DOMAIN)"
      if [ -f "$PLIST_FILE" ]; then
        echo "  a plist is on disk at $PLIST_FILE — load it with --install, or remove it with --uninstall"
      fi
    fi
    ;;
  install)
    mkdir -p "$(dirname "$PLIST_FILE")"
    if is_loaded; then
      if [ -f "$PLIST_FILE" ] && cmp -s "$PLIST_TMP" "$PLIST_FILE"; then
        echo "unchanged: $LABEL is loaded with exactly this plist (daily $DAILY_AT)"
        exit 0
      fi
      launchctl bootout "$DOMAIN/$LABEL" >/dev/null    # a changed plist only takes effect after a reload
    fi
    cp "$PLIST_TMP" "$PLIST_FILE"
    launchctl bootstrap "$DOMAIN" "$PLIST_FILE"
    echo "installed: $LABEL -> $PLIST_FILE (daily $DAILY_AT, db $DB_NAME, log $LOG_FILE)"
    ;;
  uninstall)
    if is_loaded; then
      launchctl bootout "$DOMAIN/$LABEL" >/dev/null
      echo "unloaded: $LABEL"
    else
      echo "was not loaded: $LABEL"
    fi
    rm -f "$PLIST_FILE"
    echo "removed: $PLIST_FILE"
    ;;
esac
