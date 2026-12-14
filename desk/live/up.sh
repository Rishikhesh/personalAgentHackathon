#!/usr/bin/env bash
# Bring up the live stack for one task: world proxy + public tunnel, Notte browser + MCP bridge + tunnel.
# Usage: desk/live/up.sh restock-office-kitchen     (writes desk/live/state/*.json; stop with desk/live/down.sh)
set -euo pipefail
cd "$(dirname "$0")/../.."
TASK=${1:-restock-office-kitchen}
ST=desk/live/state; mkdir -p $ST
BENCH=$PWD/personal-agent-bench

tunnel() { # port -> public https url: named Cloudflare tunnel `desk` (state/cf-desk.yml routes desk-p<port>.rishikhesh.com), no expiry
  pgrep -qf "tunnel --no-autoupdate run 32bb5ddb" || { nohup cloudflared --config "$PWD/$ST/cf-desk.yml" tunnel --no-autoupdate run 32bb5ddb-b819-47ec-b350-f79ab5f81c6a > "$ST/cf-desk.log" 2>&1 < /dev/null & sleep 5; }
  echo "https://desk-p$1.rishikhesh.com"
}

# 1. world
"$BENCH/.venv/bin/python" desk/live/hosted_world_proxy.py --bench-dir "$BENCH" --task "$TASK" --port 8788 \
  --public-base-file "$ST/world_url" > "$ST/world.log" 2>&1 &
echo $! > "$ST/world.pid"
WORLD=$(tunnel 8788); echo "$WORLD" > "$ST/world_url"
for _ in $(seq 30); do curl -fsS "$WORLD/__health" >/dev/null 2>&1 && break; sleep 2; done

# 2. Notte browser (cloud) + Playwright MCP bridge on its CDP
uv run --env-file .env.local python - > "$ST/notte.json" <<'PY'
import json, os
from notte_sdk import NotteClient
c = NotteClient()
s = c.sessions.start(headless=True, max_duration_minutes=60, idle_timeout_minutes=30,
                     extra_http_headers={"X-Pinggy-No-Screen": "1"})  # skip the tunnel warning page
d = c.sessions.debug_info(session_id=s.session_id)
print(json.dumps({"session_id": s.session_id, "cdp_url": d.ws.cdp, "viewer_url": d.debug_url}))
PY
chmod 600 "$ST/notte.json"
CDP=$(python3 -c "import json;print(json.load(open('$ST/notte.json'))['cdp_url'])")
npx -y @playwright/mcp@0.0.68 --cdp-endpoint "$CDP" --host 127.0.0.1 --port 8939 --allowed-hosts '*' \
  --output-mode stdout > "$ST/pwmcp.log" 2>&1 &
echo $! > "$ST/pwmcp.pid"
BROWSER=$(tunnel 8939)/mcp
EVENTS=${DESK_PUBLIC_URL:-https://desk.rishikhesh.com}   # the demo page (desk/ui/server.py), so Desk can stream its steps from inside smol

python3 - "$ST" "$WORLD" "$BROWSER" "$EVENTS" <<'PY'
import json, sys
st, world, browser, events = sys.argv[1:]
n = json.load(open(f"{st}/notte.json"))
json.dump({"world": world, "browser_mcp": browser, "events": events, "notte_session": n["session_id"], "viewer": n["viewer_url"]},
          open(f"{st}/live.json", "w"), indent=1)
PY
cat "$ST/live.json"
