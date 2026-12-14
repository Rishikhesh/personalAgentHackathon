#!/usr/bin/env bash
# Stop the live stack and the Notte session (stops billing, archives the recording).
cd "$(dirname "$0")/../.."; ST=desk/live/state
for p in "$ST"/*.pid; do [ -f "$p" ] && kill "$(cat "$p")" 2>/dev/null; rm -f "$p"; done
[ -f "$ST/notte.json" ] && uv run --env-file .env.local python -c "
import json; from notte_sdk import NotteClient
NotteClient().sessions.stop(session_id=json.load(open('$ST/notte.json'))['session_id']); print('notte stopped')"
