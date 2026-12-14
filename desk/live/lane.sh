#!/usr/bin/env bash
# One extra lane for parallel errands: its own world proxy (shop) + Notte browser + Playwright MCP bridge + tunnels.
# Lane 0 is the one up.sh makes. Usage: desk/live/lane.sh 1 [task]   (then desk/live/lane.sh 2 ...)
# Writes desk/live/state/lane-N.json; the demo server picks it up on the next errand. Stop: desk/live/lane.sh N stop
set -euo pipefail
cd "$(dirname "$0")/../.."
N=${1:?lane number (1, 2, ...)}; TASK=${2:-restock-office-kitchen}
ST=desk/live/state; BENCH=$PWD/personal-agent-bench
WPORT=$((8800 + N)); MPORT=$((8940 + N))
[ "$N" -le 3 ] || { echo "lanes 1-3 only (cf-desk.yml routes ports 8801-8803, 8941-8943)" >&2; exit 1; }

if [ "$TASK" = stop ]; then
  for f in "$ST"/lane-$N-*.pid; do [ -f "$f" ] && kill "$(cat "$f")" 2>/dev/null || true; rm -f "$f"; done
  python3 - "$ST/lane-$N.json" <<'PY' || true
import json, sys, subprocess, os
d = json.load(open(sys.argv[1])); os.remove(sys.argv[1])
subprocess.run(["uv", "run", "--env-file", ".env.local", "python", "-c",
                f"from notte_sdk import NotteClient; NotteClient().sessions.stop(session_id='{d['notte_session']}')"])
PY
  exit 0
fi

tunnel() { # port -> public https url: named Cloudflare tunnel `desk` (state/cf-desk.yml routes desk-p<port>.rishikhesh.com), no expiry
  pgrep -qf "tunnel --no-autoupdate run 32bb5ddb" || { nohup cloudflared --config "$PWD/$ST/cf-desk.yml" tunnel --no-autoupdate run 32bb5ddb-b819-47ec-b350-f79ab5f81c6a > "$ST/cf-desk.log" 2>&1 < /dev/null & sleep 5; }
  echo "https://desk-p$1.rishikhesh.com"
}

# 1. this lane's world (the server restarts it per errand with the right task)
DESK_HOLD_KAI=1 "$BENCH/.venv/bin/python" desk/live/hosted_world_proxy.py --bench-dir "$BENCH" --task "$TASK" \
  --port $WPORT --public-base-file "$ST/lane-$N-world_url" > "$ST/lane-$N-world.log" 2>&1 &
echo $! > "$ST/lane-$N-world.pid"
WORLD=$(tunnel $WPORT); echo "$WORLD" > "$ST/lane-$N-world_url"

# 2. this lane's Notte browser + MCP bridge
NOTTE=$(uv run --env-file .env.local python - <<'PY'
import json
from notte_sdk import NotteClient
c = NotteClient()
s = c.sessions.start(headless=True, max_duration_minutes=60, idle_timeout_minutes=30,
                     extra_http_headers={"X-Pinggy-No-Screen": "1"})
d = c.sessions.debug_info(session_id=s.session_id)
print(json.dumps({"session_id": s.session_id, "cdp_url": d.ws.cdp, "viewer_url": d.debug_url}))
PY
)
CDP=$(python3 -c "import json,sys;print(json.loads(sys.argv[1])['cdp_url'])" "$NOTTE")
npx -y @playwright/mcp@0.0.68 --cdp-endpoint "$CDP" --host 127.0.0.1 --port $MPORT --allowed-hosts '*' \
  --output-mode stdout > "$ST/lane-$N-pwmcp.log" 2>&1 &
echo $! > "$ST/lane-$N-pwmcp.pid"
BROWSER=$(tunnel $MPORT)/mcp

python3 - "$ST/lane-$N.json" "$N" "$WORLD" "$WPORT" "$BROWSER" "$NOTTE" <<'PY'
import json, os, sys
out, n, world, port, browser, notte = sys.argv[1:]
nt = json.loads(notte)
json.dump({"lane": int(n), "world": world, "world_port": int(port), "browser_mcp": browser,
           "notte_session": nt["session_id"], "viewer": nt["viewer_url"]}, open(out, "w"), indent=1)
os.chmod(out, 0o600)
PY
cat "$ST/lane-$N.json"
