#!/usr/bin/env bash
# Bring up the whole demo: lane 0 (up.sh), lane 1, then the page server on :8790. Log: desk/live/state/start_all.log
# Run detached so closing a terminal can't take it down:  python3 -c "import subprocess;subprocess.Popen(['desk/live/start_all.sh'],start_new_session=True)"
cd "$(dirname "$0")/../.."; ST=desk/live/state
exec > "$ST/start_all.log" 2>&1
desk/live/up.sh "${1:-restock-office-kitchen}" && desk/live/lane.sh 1 "${1:-restock-office-kitchen}"
.venv/bin/python desk/ui/server.py > "$ST/ui.log" 2>&1 &
echo $! > "$ST/ui.pid"; echo up
