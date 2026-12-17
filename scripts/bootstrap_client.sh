#!/usr/bin/env bash
# scripts/bootstrap_client.sh
# Idempotent multi-device setup for xBrain (MCP + global rules + zero-dep session scanner).
set -euo pipefail

MODE="remote"
HOST_ID=""
BASE_URL=""
INTERVAL=1200
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --mode) MODE="$2"; shift 2 ;;
    --host-id) HOST_ID="$2"; shift 2 ;;
    --url) BASE_URL="$2"; shift 2 ;;
    --interval) INTERVAL="$2"; shift 2 ;;
    -h|--help)
      echo "Usage: $0 [--mode remote|local] [--host-id <id>] [--url <http://...>] [--interval <sec>]"
      exit 0
      ;;
    *) echo "Unknown arg: $1" >&2; exit 1 ;;
  esac
done

if [[ "$MODE" != "remote" && "$MODE" != "local" ]]; then
  echo "Invalid --mode: $MODE (expected remote or local)" >&2
  exit 1
fi

# Resolve stable host id and URL (prefer ~/.config/xbrain/client.env, fallback to ~/.config/homebrain/client.env)
CLIENT_ENV="$HOME/.config/xbrain/client.env"
LEGACY_CLIENT_ENV="$HOME/.config/homebrain/client.env"
if [[ -z "$BASE_URL" && -f "$CLIENT_ENV" ]]; then
  BASE_URL="$(grep -E '^(XBRAIN_URL|HOMEBRAIN_URL)=' "$CLIENT_ENV" | head -n1 | cut -d= -f2- | tr -d '"' | tr -d "'" || true)"
fi
if [[ -z "$BASE_URL" && -f "$LEGACY_CLIENT_ENV" ]]; then
  BASE_URL="$(grep -E '^(XBRAIN_URL|HOMEBRAIN_URL)=' "$LEGACY_CLIENT_ENV" | head -n1 | cut -d= -f2- | tr -d '"' | tr -d "'" || true)"
fi
if [[ -z "$BASE_URL" ]]; then
  if [[ "$MODE" == "local" ]]; then
    BASE_URL="http://127.0.0.1:8765"
  else
    BASE_URL="http://127.0.0.1:18765"
  fi
fi

if [[ -z "$HOST_ID" && -f "$CLIENT_ENV" ]]; then
  HOST_ID="$(grep -E '^(XBRAIN_HOST_ID|HOMEBRAIN_HOST_ID)=' "$CLIENT_ENV" | head -n1 | cut -d= -f2- | tr -d '"' | tr -d "'" || true)"
fi
if [[ -z "$HOST_ID" && -f "$LEGACY_CLIENT_ENV" ]]; then
  HOST_ID="$(grep -E '^(XBRAIN_HOST_ID|HOMEBRAIN_HOST_ID)=' "$LEGACY_CLIENT_ENV" | head -n1 | cut -d= -f2- | tr -d '"' | tr -d "'" || true)"
fi
if [[ -z "$HOST_ID" ]]; then
  if [[ "$(uname -s)" == "Darwin" ]]; then
    HOST_ID="$(scutil --get LocalHostName 2>/dev/null || true)"
  fi
  if [[ -z "$HOST_ID" || "$HOST_ID" == "localhost" || "$HOST_ID" == "bogon" ]]; then
    HOST_ID="$(hostname -s 2>/dev/null || echo mac-client)"
  fi
fi

mkdir -p "$HOME/.config/xbrain" "$HOME/.config/homebrain" "$HOME/.local/bin" "$HOME/.claude" "$HOME/.gemini"

cat > "$CLIENT_ENV" <<EOF
XBRAIN_HOST_ID=$HOST_ID
XBRAIN_URL=$BASE_URL
EOF

cat > "$LEGACY_CLIENT_ENV" <<EOF
HOMEBRAIN_HOST_ID=$HOST_ID
HOMEBRAIN_URL=$BASE_URL
EOF

# Install zero-dependency scanner (canonical + legacy alias)
cp "$SCRIPT_DIR/scan_sessions.py" "$HOME/.local/bin/xbrain-scan-sessions.py"
chmod 755 "$HOME/.local/bin/xbrain-scan-sessions.py"
cp "$SCRIPT_DIR/scan_sessions.py" "$HOME/.local/bin/homebrain-scan-sessions.py"
chmod 755 "$HOME/.local/bin/homebrain-scan-sessions.py"

# Install tunnel only in remote mode if no existing tunnel launchd is present (new or legacy name)
if [[ "$MODE" == "remote" && "$(uname -s)" == "Darwin" ]]; then
  mkdir -p "$HOME/Library/LaunchAgents"
  # any existing tunnel agent (new or legacy name, any user prefix) means "already set up"
  if ! ls "$HOME/Library/LaunchAgents" 2>/dev/null | grep -q -E '(xbrain|homebrain)[.-]tunnel.*\.plist$'; then
    cp "$SCRIPT_DIR/laptop_tunnel.sh" "$HOME/.local/bin/xbrain-laptop-tunnel.sh"
    chmod 755 "$HOME/.local/bin/xbrain-laptop-tunnel.sh"
    cat > "$HOME/Library/LaunchAgents/com.xbrain.tunnel.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.xbrain.tunnel</string>
  <key>ProgramArguments</key>
  <array>
    <string>$HOME/.local/bin/xbrain-laptop-tunnel.sh</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>/tmp/xbrain-tunnel.log</string>
  <key>StandardErrorPath</key>
  <string>/tmp/xbrain-tunnel.log</string>
</dict>
</plist>
EOF
    launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.xbrain.tunnel.plist" 2>/dev/null || \
      launchctl kickstart -k "gui/$(id -u)/com.xbrain.tunnel" 2>/dev/null || true
  fi
fi

# Update ~/.claude.json MCP endpoint + inject rules into ~/.claude/CLAUDE.md and ~/.gemini/GEMINI.md
/usr/bin/python3 - "$BASE_URL" "$SCRIPT_DIR/xbrain_rules_block.md" <<'PYEOF'
import json
import pathlib
import re
import sys

base_url = sys.argv[1].rstrip("/")
rules_block = pathlib.Path(sys.argv[2]).read_text(encoding="utf-8").strip()

claude_json = pathlib.Path.home() / ".claude.json"
data = {}
if claude_json.exists():
    try:
        data = json.loads(claude_json.read_text(encoding="utf-8"))
    except ValueError:
        data = {}
mcp_servers = data.setdefault("mcpServers", {})
mcp_servers["homebrain"] = {"type": "http", "url": f"{base_url}/mcp"}
claude_json.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

xbrain_anchor_re = re.compile(r"<!-- XBRAIN:START -->.*?<!-- XBRAIN:END -->", re.DOTALL)
anchor_re = re.compile(r"<!-- HOMEBRAIN:START -->.*?<!-- HOMEBRAIN:END -->", re.DOTALL)
legacy_re = re.compile(
    r"## (?:xBrain|HomeBrain) Knowledge Base Routing Rules.*?(?=\n## |\Z)",
    re.DOTALL,
)

for target in (pathlib.Path.home() / ".claude" / "CLAUDE.md", pathlib.Path.home() / ".gemini" / "GEMINI.md"):
    target.parent.mkdir(parents=True, exist_ok=True)
    existing = target.read_text(encoding="utf-8") if target.exists() else ""
    if xbrain_anchor_re.search(existing):
        updated = xbrain_anchor_re.sub(rules_block, existing, count=1)
    elif anchor_re.search(existing):
        updated = anchor_re.sub(rules_block, existing, count=1)
    elif legacy_re.search(existing):
        updated = legacy_re.sub(rules_block, existing, count=1)
    elif existing.strip():
        updated = rules_block + "\n\n" + existing.lstrip()
    else:
        updated = rules_block + "\n"
    if not updated.endswith("\n"):
        updated += "\n"
    target.write_text(updated, encoding="utf-8")
PYEOF

# Install periodic background session scanner (dev.xbrain.scan-sessions; migrates a legacy com.homebrain.session-scan job)
if [[ "$(uname -s)" == "Darwin" ]]; then
  mkdir -p "$HOME/Library/LaunchAgents"
  SCAN_PLIST="$HOME/Library/LaunchAgents/dev.xbrain.scan-sessions.plist"
  LEGACY_SCAN_PLIST="$HOME/Library/LaunchAgents/com.homebrain.session-scan.plist"
  cat > "$SCAN_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>dev.xbrain.scan-sessions</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/python3</string>
    <string>$HOME/.local/bin/xbrain-scan-sessions.py</string>
    <string>--mode</string>
    <string>live</string>
    <string>--min-idle-minutes</string>
    <string>20</string>
  </array>
  <key>StartInterval</key>
  <integer>$INTERVAL</integer>
  <key>RunAtLoad</key>
  <true/>
  <key>StandardOutPath</key>
  <string>/tmp/xbrain-session-scan.log</string>
  <key>StandardErrorPath</key>
  <string>/tmp/xbrain-session-scan.log</string>
</dict>
</plist>
EOF
  launchctl bootout "gui/$(id -u)/com.homebrain.session-scan" 2>/dev/null || true
  if [[ -f "$LEGACY_SCAN_PLIST" ]]; then
    mv "$LEGACY_SCAN_PLIST" "$LEGACY_SCAN_PLIST.bak-$(date +%Y%m%d)"
  fi
  launchctl bootout "gui/$(id -u)/dev.xbrain.scan-sessions" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$SCAN_PLIST"
  echo "Loaded launchd dev.xbrain.scan-sessions (interval=${INTERVAL}s)"
else
  CRON_CMD="/usr/bin/python3 $HOME/.local/bin/xbrain-scan-sessions.py --mode live --min-idle-minutes 20 >> /tmp/xbrain-session-scan.log 2>&1"
  (crontab -l 2>/dev/null | grep -v -E "homebrain-scan-sessions.py|xbrain-scan-sessions.py"; echo "*/20 * * * * $CRON_CMD") | crontab -
  echo "Installed cron job for xbrain-scan-sessions.py"
fi

echo "xBrain client bootstrapped: mode=$MODE host_id=$HOST_ID url=$BASE_URL"
