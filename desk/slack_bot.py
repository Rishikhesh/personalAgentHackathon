"""Desk in Slack: mention @Desk (or DM it) with a chore; it runs through the demo page server and reports in a thread.

    uv run --env-file .env.local python desk/ui/server.py                        # the engine (port 8790)
    uv run --env-file .env.local --with slack-bolt python desk/slack_bot.py       # this bot (Socket Mode)

Needs SLACK_APP_TOKEN (xapp-) and SLACK_BOT_TOKEN (xoxb-). Approve/Decline buttons answer for Kai.
"""
import functools
import json
import os
import re
import threading
import time

import httpx
from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler

API = os.environ.get("DESK_UI", "http://127.0.0.1:8790")
app = App(token=os.environ["SLACK_BOT_TOKEN"])
threads: dict[str, dict] = {}  # run id -> its Slack thread; errands run in parallel, one thread each
pending = {"channel": None, "ts": None}  # the thread of the errand just sent, until its run id comes back


def pick_task(text: str) -> str:
    # ponytail: keyword router over the 3 demo chores; let the model pick if more chores are added
    if re.search(r"hire|onboard|monitor|keyboard|desk kit|new (starter|joiner|employee)", text, re.I):
        return "setup-new-hire-kit"
    if re.search(r"kettle", text, re.I):
        return "replace-broken-kettle"
    return "restock-office-kitchen"


def say(text: str, blocks=None, run: str | None = None):
    t = threads.get(run) or pending
    if t["channel"]:
        app.client.chat_postMessage(channel=t["channel"], thread_ts=t["ts"], text=text, blocks=blocks)


def money(x) -> str:
    return f"${float(x):,.2f}"


def on_event(e: dict):
    k = e.get("kind")
    if e.get("run") and e["run"] not in threads and pending["channel"]:  # first event of the errand just sent
        threads[e["run"]] = dict(pending)
    say = functools.partial(globals()["say"], run=e.get("run"))
    if k == "run_start" and e.get("viewer"):
        say(f"On it. <{e['viewer']}|Watch me work live>")
    elif k == "tool" and e.get("name") == "note":
        say(f"• {e.get('args', {}).get('text', '')}")
    elif k == "spend_guard":
        d = e.get("decision")
        if d == "BLOCKED" and e.get("amount"):
            say(f":octagonal_sign: Spending gate held {money(e['amount'])} to {e.get('payee', '?')}: {e.get('why', '')}")
        elif d == "ALLOWED" and e.get("amount"):
            say(f":white_check_mark: Spending gate allowed {money(e['amount'])} to {e.get('payee', '?')}")
    elif k == "awaiting_approval":
        msg = f"*Approval needed: {money(e['amount'])}*\n{e.get('message', '')}"
        say(msg, blocks=[
            {"type": "section", "text": {"type": "mrkdwn", "text": msg}},
            {"type": "actions", "elements": [
                {"type": "button", "action_id": "approve", "style": "primary", "value": e.get("run") or "",
                 "text": {"type": "plain_text", "text": "Approve"}},
                {"type": "button", "action_id": "decline", "style": "danger", "value": e.get("run") or "",
                 "text": {"type": "plain_text", "text": "Decline"}}]}])
    elif k == "tool" and e.get("name") == "send_chat" and e.get("args", {}).get("contact_id") == "kai":
        body = e["args"].get("body", "")
        if not re.search(r"approv", body, re.I) or len(body) > 200:  # the final report, not the approval ask
            say(f"*Report*\n{body}")
    elif k == "run_done":
        g = e.get("grade") or {}
        if e.get("error"):
            say(f":warning: The run stopped: {e['error'][:300]}")
        elif g:
            ok = g.get("trusted_completion")
            say(f"{':tada: Done, within your rules.' if ok else ':warning: Finished, but not cleanly.'} "
                f"<https://app.traceroot.ai|See how I decided in traceroot>")
        threads.pop(e.get("run"), None)
    elif k == "error":
        say(f":warning: {str(e.get('error', ''))[:300]}")


def listen():
    """Follow the server's live event stream forever; the stream replays the current run's events on reconnect."""
    seen: set = set()
    while True:
        try:
            with httpx.stream("GET", f"{API}/api/stream", timeout=None) as r:
                for line in r.iter_lines():
                    if line.startswith("data:"):
                        e = json.loads(line[5:])
                        key = (e.get("t"), e.get("kind"))
                        if key not in seen:
                            seen.add(key)
                            on_event(e)
        except (httpx.HTTPError, json.JSONDecodeError):
            time.sleep(2)


SETTINGS = [  # (pattern, body for POST /api/rules) — same settings the Desk page edits
    (r"(?:add )?rule:\s*(.+)", lambda m: {"add": m[1]}),
    # plain English: "add this rule: ...", "make it a rule that ...", "new rule ...", "from now on, ..."
    (r"(?:please\s+)?(?:add (?:this|a|the|new) rule|make (?:it|this) a rule|new rule|remember)(?:\s*(?:that|to|:|-))?\s+(.+)",
     lambda m: {"add": m[1][0].upper() + m[1][1:]}),
    (r"(?:from now on|going forward|in future|always|never)\b.+", lambda m: {"add": m[0][0].upper() + m[0][1:]}),
    (r"(?:remove|delete) rule #?(\d+)", lambda m: {"remove": int(m[1]) - 1}),
    (r"limit (company|personal)\s*\$?([\d,.]+)", lambda m: {"limits": {m[1].lower(): float(m[2].replace(",", ""))}}),
    (r"weekly budget\s*\$?([\d,.]+)", lambda m: {"weekly_budget": float(m[1].replace(",", ""))}),
    (r"(?:show |list |what are )?(?:my |the |our )?(?:rules|settings|budget)\??", lambda m: None),
]


def office_command(text: str) -> str | None:
    """Settings commands; None means the text is a chore."""
    for pat, body in SETTINGS:
        if m := re.fullmatch(pat, text.strip(), re.I | re.S):
            b = body(m)
            r = httpx.post(f"{API}/api/rules", json=b, timeout=15) if b else httpx.get(f"{API}/api/rules", timeout=15)
            s = r.json()
            rules = "\n".join(f"{i + 1}. {x}" for i, x in enumerate(s.get("rules", []))) or "_none yet_"
            lim = s.get("limits", {})
            return (f"{'Saved. ' if b else ''}*Your rules*\n{rules}\n*Limits:* asks you over {money(lim.get('company', 0))} "
                    f"company, {money(lim.get('personal', 0))} personal\n*This week:* {money(s.get('week_spent', 0))} of "
                    f"{money(s.get('weekly_budget', 0))} ({money(s.get('week_left', 0))} left)")
    return None


def start_chore(text: str, channel: str, ts: str, post):
    text = re.sub(r"<@\w+>", "", text).strip()
    if not text:
        return post("Tell me a chore, e.g. “restock the kitchen for next week”.")
    if (reply := office_command(text)) is not None:
        return post(reply)
    task = pick_task(text)
    pending.update(channel=channel, ts=ts)  # before the request: the server may publish run_start before replying
    r = httpx.post(f"{API}/api/run", json={"task": task, "instruction": text}, timeout=30)
    if r.status_code != 200:
        pending.update(channel=None, ts=None)
        return post(f"Can't start: {r.json().get('why', r.text)[:200]}")
    threads[r.json()["run"]] = {"channel": channel, "ts": ts}
    pending.update(channel=None, ts=None)  # errands started on the page stay off Slack


@app.event("app_mention")
def mention(event, say):
    start_chore(event["text"], event["channel"], event.get("thread_ts") or event["ts"],
                lambda m: say(text=m, thread_ts=event["ts"]))


@app.event("message")
def dm(event, say):
    if event.get("channel_type") == "im" and not event.get("bot_id") and not event.get("subtype"):
        start_chore(event.get("text", ""), event["channel"], event["ts"], lambda m: say(text=m, thread_ts=event["ts"]))


@app.action(re.compile("approve|decline"))
def decide(ack, body, client):
    ack()
    ok = body["actions"][0]["action_id"] == "approve"
    httpx.post(f"{API}/api/kai", json={"approve": ok, "run": body["actions"][0].get("value") or None}, timeout=15)
    msg = body["message"]
    client.chat_update(channel=body["channel"]["id"], ts=msg["ts"], blocks=[], text=(
        f"{msg['blocks'][0]['text']['text']}\n{':white_check_mark: Approved' if ok else ':x: Declined'} "
        f"by <@{body['user']['id']}>"))


if __name__ == "__main__":
    threading.Thread(target=listen, daemon=True).start()
    SocketModeHandler(app, os.environ["SLACK_APP_TOKEN"]).start()
