"""Notte Function: start one Beto routine on its schedule.

Deployed per routine with `notte functions create --file desk/notte_fn/routine.py`, then given one schedule per
"when" row (AWS cron, UTC). Notte is the clock; Beto does the errand. On each tick it asks Beto's server to start the
errand, the same as a person typing it. Cron cannot say "every other week", so each schedule passes every_weeks and
week_offset and this skips the weeks that are not its turn.
"""
import datetime
import json
import urllib.request
from zoneinfo import ZoneInfo


def run(beto_url: str, instruction: str, task: str = "", every_weeks: int = 1, week_offset: int = 0) -> dict:
    """Start the routine's errand on Beto, if this is its week.

    Args:
        beto_url: Beto's public page, e.g. https://desk.example.com
        instruction: the errand, in the manager's words.
        task: optional chore id the errand runs against.
        every_weeks: 1 = every week, 2 = every other week, ...
        week_offset: which week of the cycle is "on" (ISO week number modulo every_weeks).
    """
    week = datetime.datetime.now(ZoneInfo("America/Los_Angeles")).isocalendar()[1]  # Beto counts weeks in Pacific time
    if int(every_weeks) > 1 and week % int(every_weeks) != int(week_offset):
        return {"skipped": True, "why": f"not this week (week {week}, every {every_weeks})"}
    body = {"instruction": instruction, **({"task": task} if task else {})}
    req = urllib.request.Request(beto_url.rstrip("/") + "/api/run", data=json.dumps(body).encode(), method="POST",
                                 headers={"content-type": "application/json", "user-agent": "BetoRoutine/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return {"started": True, **json.loads(r.read() or b"{}")}
    except urllib.error.HTTPError as e:  # 409 = every lane busy; ponytail: no retry, the next tick runs it
        return {"started": False, "status": e.code, "why": e.read().decode()[:300]}
