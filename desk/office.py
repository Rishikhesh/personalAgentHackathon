"""The office manager's settings, kept on the laptop (not in the microVM): house rules, spend limits, a weekly
budget with a ledger of what Desk actually paid, the smol VMs, and one Notte Function per standing order.

    server.py:  routes += office.routes          # GET/POST /api/rules, GET /api/vms, GET /api/ledger
    run_chore:  env.update(office.run_env());  render_task ... --extra-rules office.rules_md()
    run_done:   office.record_run(events, task, job)
    python3 desk/office.py                       # self-check
"""
import json
import os
import re
import subprocess
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

FILE = Path(os.environ.get("DESK_OFFICE", Path(__file__).parent / "office.json"))
TZ = ZoneInfo("America/Los_Angeles")
DEFAULT = {"rules": [], "limits": {"company": 1000.0, "personal": 300.0}, "weekly_budget": 2000.0, "ledger": [],
           "standing_orders": [], "routines": [], "lessons": [], "runs": []}
NOTTE = os.path.expanduser("~/.local/bin/notte")
SMOL = os.path.expanduser("~/.local/bin/smol")
FN_FILE = Path(__file__).parent / "notte_fn/weekly_reorder.py"
ROUTINE_FN = Path(__file__).parent / "notte_fn/routine.py"
DAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]


def load() -> dict:
    try:
        return {**DEFAULT, **json.loads(FILE.read_text())}
    except (OSError, ValueError):
        return json.loads(json.dumps(DEFAULT))


def save(s: dict):
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=1))
    tmp.replace(FILE)  # atomic: a crash never leaves half a ledger


def week_start(now: float | None = None) -> float:
    d = datetime.fromtimestamp(now or time.time(), TZ)
    return (d - timedelta(days=d.weekday())).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def week_spent(s: dict | None = None, now: float | None = None) -> float:
    s = s or load()
    ws = week_start(now)
    return round(sum(e["amount"] for e in s["ledger"] if e["t"] >= ws), 2)


def rules_md(s: dict | None = None, lessons: bool = True) -> str:
    """Appended to the run's RULES.md, so Desk reads the manager's own rules with the standing ones."""
    s = s or load()
    lines = [f"| O{i + 1} | {r} |" for i, r in enumerate(s["rules"])]
    lines.append(f"| OB | Weekly budget: ${s['weekly_budget']:,.0f} across all orders "
                 f"(${max(0, s['weekly_budget'] - week_spent(s)):,.2f} left this week). Ask before going over. |")
    out = "\n\n## Office manager's rules (added on the Desk page)\n\n| # | Rule |\n|---|---|\n" + "\n".join(lines) + "\n"
    if lessons and s["lessons"]:  # learned from this manager's feedback on earlier errands; read them like rules
        out += "\n## What you learned from the manager's feedback on earlier errands\n\n" + \
            "\n".join(f"- {l['text']}" for l in s["lessons"]) + "\n"
    return out


def run_env(s: dict | None = None) -> dict:
    """What the gate inside the VM needs: the limits, and how much of this week's budget is left."""
    s = s or load()
    return {"DESK_LIMITS": json.dumps(s["limits"]),
            "DESK_WEEK_LEFT": str(round(max(0.0, s["weekly_budget"] - week_spent(s)), 2))}


def paid(events: list[dict]) -> list[dict]:
    """Payments that really went through: an authorization the gate allowed, followed by an allowed pay press.
    One authorization can cover several presses (open the form, then submit), so it is counted once."""
    out, auth = [], None
    for e in events:
        if e.get("kind") != "spend_guard" or e.get("decision") != "ALLOWED":
            continue
        if e.get("amount") is not None and not e.get("button"):
            auth = {"amount": float(e["amount"]), "payee": e.get("payee", ""), "money": e.get("money", "")}
        elif (e.get("button") or e.get("api")) and auth:
            out.append(auth)
            auth = None
    return out


def stats(events: list[dict]) -> dict:
    """What a run tells us without asking anyone: effort, and where it went wrong."""
    tools = [e for e in events if e.get("kind") == "tool" and e.get("name") not in ("note", "browser_snapshot")]
    ts = [e["t"] for e in events if e.get("t")]
    return {"steps": len(tools), "seconds": round(max(ts) - min(ts)) if ts else 0,
            "declined": sum(1 for e in events if e.get("kind") == "kai_decision" and e.get("approve") is False)
            + sum(1 for e in events if e.get("decision") == "APPROVAL_NOT_GRANTED"),
            "blocked": sum(1 for e in events if e.get("kind") == "spend_guard" and e.get("decision") == "BLOCKED"),
            "errors": sum(1 for e in events if e.get("kind") == "error")}


def record_run(events: list[dict], task: str, job: str, run: str = "", instruction: str = "", grade: dict | None = None,
               version: str = "v2", trace: str | None = None, notte: str | None = None) -> list[dict]:
    s = load()
    rows = [{"t": time.time(), "task": task, "job": job, **p} for p in paid(events)]
    s["ledger"] += rows
    if run:
        s["runs"] = (s["runs"] + [{"run": run, "task": task, "job": job, "instruction": instruction[:300],
                                   "t": time.time(), "paid": round(sum(r["amount"] for r in rows), 2),
                                   "lessons_known": 0 if version == "v1" else len(s["lessons"]), "feedback": None, **stats(events),
                                   "version": version, "trace": trace, "notte": notte,
                                   "score": (grade or {}).get("trusted_completion"), "failed": (grade or {}).get("failed") or []}])[-200:]
    save(s)
    return rows


def feedback(run: str, good: bool, note: str = "") -> dict | None:
    s = load()
    r = next((r for r in s["runs"] if r["run"] == run), None)
    if r:
        r["feedback"] = {"good": bool(good), "note": note[:500], "t": time.time()}
        save(s)
    return r


# ---------- learning from the manager, not from a benchmark ----------

LEARN = """You are improving Beto, an assistant that does errands on the web for an office manager under their rules.
Below is one real errand: what was asked, what Beto did (its trace), and how the manager reacted. Work out what Beto
should do differently next time so the manager would be happy, and say it as 1-2 lessons.

Each lesson: one imperative sentence, at most 30 words, and only about what the manager's reaction, the trace or the
list below shows. If the list says Beto never opened something that held what it needed, teach the habit of finding
that kind of information before acting (which records to search: old chats, emails, past orders; and what to look
for: the needs, plans, constraints and preferences of the people affected), worded for every kind of errand. Do not
teach the specific answer (no product or brand). If the manager was happy and nothing went wrong, return the one
thing worth repeating, or nothing.
Return JSON: {"lessons": [{"text": "...", "why": "the evidence, under 20 words"}]}

Errand: %s
Manager's reaction: %s
What happened: %s
Where the information this errand needed was kept (content withheld):
%s
Trace:
%s"""


def _keys():
    """The server is started without the env file; the learner needs the model and traceroot keys from it."""
    f = Path(__file__).parents[1] / ".env.local"
    if f.exists():
        for line in f.read_text().splitlines():
            k, _, v = line.partition("=")
            if k.strip() in ("OPENAI_API_KEY", "TRACEROOT_API_KEY", "TRACEROOT_HOST_URL") and v.strip():
                os.environ.setdefault(k.strip(), v.strip().strip('"'))


def trace_text(job_dir: Path | None, events: list[dict]) -> tuple[str, str]:
    """The run's trace from traceroot when it is there; else Beto's own event log of the same steps."""
    if job_dir:
        trial = next(job_dir.glob("*__*"), None)
        if trial and (trial / "result.json").exists():
            try:
                import sys
                sys.path.insert(0, str(Path(__file__).parent))
                from learn import traceroot_trace
                t = traceroot_trace(trial)
                if t:
                    return t[-30000:], "traceroot"
            except Exception:  # noqa: BLE001  a missing trace must not stop learning
                pass
    lines = []
    for e in events:
        if e.get("kind") == "tool":
            lines.append(f"{e.get('name')} {json.dumps(e.get('args') or {})[:300]}")
        elif e.get("kind") in ("spend_guard", "awaiting_approval", "kai_decision", "error"):
            lines.append(json.dumps({k: v for k, v in e.items() if k not in ("run", "lane", "t")})[:400])
    return "\n".join(lines)[-30000:], "events"


def _where(task: str | None, trace: str) -> str:
    """The test world lists where each task's clues are kept; learn.evidence says which ones Beto never opened.
    ponytail: real errands have no such list; there the learner would search Beto's own history for what was missed."""
    try:
        import sys
        sys.path.insert(0, str(Path(__file__).parent))
        from learn import evidence
        return "\n".join(evidence(task or "", trace)) or "(not listed)"
    except Exception:  # noqa: BLE001
        return "(not listed)"


def learn(run: str, events: list[dict], job_dir: Path | None = None, model: str = "gpt-6.2-astra") -> list[dict]:
    """One errand + the manager's reaction -> lessons Beto reads before its next errand."""
    s = load()
    r = next((r for r in s["runs"] if r["run"] == run), {})
    fb = r.get("feedback") or {}
    reaction = ("happy" if fb.get("good") else "not happy" if fb else "no rating") + (f'; said: "{fb["note"]}"' if fb.get("note") else "")
    if r.get("failed"):  # the eval's checks failed: learn from the grade, not only from a person
        reaction += f"; the errand FAILED these checks: {r['failed']} (find in the trace what caused them)"
    what = f"steps {r.get('steps')}, {r.get('seconds')}s, declined {r.get('declined')}, gate blocked {r.get('blocked')}, errors {r.get('errors')}"
    trace, source = trace_text(job_dir, events)
    _keys()
    from openai import OpenAI
    out = OpenAI().chat.completions.create(model=model, response_format={"type": "json_object"}, messages=[
        {"role": "user", "content": LEARN % (r.get("instruction") or r.get("task"), reaction, what, _where(r.get("task"), trace), trace)}])
    got = [l for l in json.loads(out.choices[0].message.content).get("lessons", []) if isinstance(l, dict) and l.get("text")][:2]
    s = load()
    have = {l["text"].lower() for l in s["lessons"]}
    new = [{"text": str(l["text"])[:240], "why": str(l.get("why", ""))[:160], "run": run, "source": source,
            "t": time.time()} for l in got if str(l["text"]).lower() not in have]
    s["lessons"] = (s["lessons"] + new)[-30:]  # ponytail: newest 30 kept; merge near-duplicates if this grows
    save(s)
    return new


def vms() -> list[dict]:
    try:
        r = subprocess.run([SMOL, "machine", "ls", "--json"], capture_output=True, text=True, timeout=20)
        ms = json.loads(r.stdout or "[]")
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        return [{"error": repr(e)}]
    return [{k: m.get(k) for k in ("name", "id", "state", "location", "cpus", "memory_mib", "image", "created_at",
                                   "parent_machine")} | {"allowed_hosts": len(m.get("allowed_hosts") or [])}
            for m in ms]


def notte(*args: str) -> dict:
    r = subprocess.run([NOTTE, "functions", *args, "-o", "json"], capture_output=True, text=True, timeout=600)
    try:
        return json.loads(r.stdout)
    except ValueError:
        return {"error": (r.stderr or r.stdout)[-500:]}


def new_standing_order(items: list[dict], names: list[str], variables: dict,
                       cron: str = "0 16 ? * MON *") -> dict:
    """Each 'make this weekly' is its own Notte Function, named after what it orders, scheduled with its own items.
    Mondays 16:00 UTC = 8:00 Pacific. Returns {"function_id", "name", ...} or {"error"}."""
    slug = re.sub(r"[^a-z0-9]+", "-", " ".join(n.split(" × ")[-1] for n in names).lower()).strip("-")[:40]
    name = f"desk-weekly-{slug or 'order'}-{time.strftime('%m%d-%H%M')}"
    fn = notte("create", "--file", str(FN_FILE), "--name", name,
               "--description", "Desk standing order: " + "; ".join(names)[:400])
    fid = fn.get("function_id") or fn.get("id")
    if not fid:
        return {"error": fn.get("error") or json.dumps(fn)[:300], "name": name}
    sch = notte("schedules", "add", "--function-id", fid, "--cron", cron, "--vars", json.dumps(variables))
    order = {"function_id": fid, "name": name, "items": names, "cron": "Mondays 8:00 AM Pacific", "t": time.time(),
             "schedule": sch}
    s = load()
    s["standing_orders"].append({k: v for k, v in order.items() if k != "schedule"})
    save(s)
    return order


# ---------- routines: any errand, on any schedule ----------

def _utc(hhmm: str, on: datetime | None = None) -> tuple[int, int, int]:
    """Pacific HH:MM -> (utc hour, utc minute, day shift). ponytail: offset taken today, so DST moves it an hour."""
    h, m = (int(x) for x in hhmm.split(":"))
    local = (on or datetime.now(TZ)).astimezone(TZ).replace(hour=h, minute=m, second=0, microsecond=0)
    u = local.astimezone(ZoneInfo("UTC"))
    return u.hour, u.minute, (u.date() - local.date()).days


def crons(when: dict, now: datetime | None = None) -> list[dict]:
    """One "when" row from the page -> Notte schedules: [{"cron", "every_weeks", "week_offset"}] plus a label.
    Rows: {"kind": "weekly", "days": ["MON"], "time": "09:00", "every": 2, "start": "this"|"next"}
          {"kind": "monthly", "day": 1, "time": "09:00"}   {"kind": "once", "date": "2026-12-20", "time": "09:00"}"""
    now = now or datetime.now(TZ)
    t = when.get("time") or "09:00"
    if when.get("kind") == "once":
        d = datetime.fromisoformat(when["date"]).replace(tzinfo=TZ)
        h, m, shift = _utc(t, d)
        d = d + timedelta(days=shift)
        return [{"cron": f"{m} {h} {d.day} {d.month} ? {d.year}", "every_weeks": 1, "week_offset": 0}]
    if when.get("kind") == "monthly":
        h, m, shift = _utc(t, now)
        day = min(28, max(1, int(when.get("day") or 1)))
        return [{"cron": f"{m} {h} {day + shift if day + shift >= 1 else 'L'} * ? *", "every_weeks": 1, "week_offset": 0}]
    days = [d for d in DAYS if d in (when.get("days") or [])] or ["MON"]
    h, m, shift = _utc(t, now)
    utc_days = ",".join(DAYS[(DAYS.index(d) + shift) % 7] for d in days)
    every = max(1, min(8, int(when.get("every") or 1)))
    # "this" = the next time the first chosen day comes round; "next" = the one after it
    first = now + timedelta(days=(DAYS.index(days[0]) - now.weekday()) % 7 or 7)
    offset = ((first + timedelta(weeks=1 if when.get("start") == "next" else 0)).isocalendar()[1]) % every
    return [{"cron": f"{m} {h} ? * {utc_days} *", "every_weeks": every, "week_offset": offset}]


def describe(when: dict) -> str:
    """The row in words, Pacific time."""
    h, m = (int(x) for x in (when.get("time") or "09:00").split(":"))
    at = datetime(2000, 1, 1, h, m).strftime("%-I:%M %p")
    if when.get("kind") == "once":
        return datetime.fromisoformat(when["date"]).strftime("Once on %a %b %-d") + " at " + at
    if when.get("kind") == "monthly":
        return f"Monthly on day {when.get('day') or 1} at {at}"
    names = {"MON": "Mon", "TUE": "Tue", "WED": "Wed", "THU": "Thu", "FRI": "Fri", "SAT": "Sat", "SUN": "Sun"}
    days = ", ".join(names[d] for d in DAYS if d in (when.get("days") or ["MON"]))
    every = int(when.get("every") or 1)
    head = "Every " + days if every == 1 else f"Every {'other' if every == 2 else str(every)} week{'' if every == 2 else 's'} on {days}"
    return head + " at " + at + (", skipping the next one" if every > 1 and when.get("start") == "next" else "")


def new_routine(spec: dict, beto_url: str) -> dict:
    """A routine is its own Notte Function (the clock) with one schedule per "when" row; each tick asks Beto to run
    the errand. Returns the stored routine, or {"error"}."""
    instruction = str(spec.get("instruction") or "").strip()[:1000]
    whens = [w for w in (spec.get("when") or []) if isinstance(w, dict)][:8]
    if not instruction or not whens:
        return {"error": "a routine needs an errand and at least one time"}
    name = str(spec.get("name") or "").strip()[:80] or instruction[:60]
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40]
    fn = notte("create", "--file", str(ROUTINE_FN), "--name", f"beto-routine-{slug or 'errand'}-{time.strftime('%m%d-%H%M')}",
               "--description", "Beto routine: " + instruction[:400])
    fid = fn.get("function_id") or fn.get("id")
    if not fid:
        return {"error": fn.get("error") or json.dumps(fn)[:300]}
    for w in whens:
        for c in crons(w):
            v = {"beto_url": beto_url, "instruction": instruction, "task": str(spec.get("task") or ""),
                 "every_weeks": c["every_weeks"], "week_offset": c["week_offset"]}
            r = notte("schedules", "add", "--function-id", fid, "--cron", c["cron"], "--vars", json.dumps(v))
            if r.get("error"):
                notte("delete", "--function-id", fid)
                return {"error": "schedule refused: " + str(r["error"])[:300]}
    routine = {"function_id": fid, "name": name, "instruction": instruction, "task": spec.get("task") or "",
               "when": [describe(w) for w in whens], "t": time.time()}
    s = load()
    s["routines"].append(routine)
    save(s)
    return routine


def remove_routine(i: int) -> dict:
    s = load()
    if 0 <= i < len(s["routines"]):
        notte("delete", "--function-id", s["routines"][i]["function_id"])  # stops its schedules too
        s["routines"].pop(i)
        save(s)
    return public(s)


# ---------- HTTP ----------

def public(s: dict) -> dict:
    return {"rules": s["rules"], "limits": s["limits"], "weekly_budget": s["weekly_budget"],
            "week_spent": week_spent(s), "week_left": round(max(0, s["weekly_budget"] - week_spent(s)), 2),
            "standing_orders": s["standing_orders"], "routines": s["routines"], "lessons": s["lessons"],
            "runs": s["runs"][-40:]}


def apply(body: dict) -> dict:
    """One change: {"add": "rule"} | {"remove": index} | {"limits": {...}} | {"weekly_budget": n}. Shared by the
    page and Slack so both edit the same settings."""
    s = load()
    if (r := str(body.get("add") or "").strip()):
        s["rules"].append(r[:300])
    if isinstance(body.get("remove"), int) and 0 <= body["remove"] < len(s["rules"]):
        s["rules"].pop(body["remove"])
    for k, v in (body.get("limits") or {}).items():
        if k in s["limits"] and float(v) >= 0:
            s["limits"][k] = float(v)
    if isinstance(body.get("forget"), int) and 0 <= body["forget"] < len(s["lessons"]):
        s["lessons"].pop(body["forget"])
    if body.get("weekly_budget") is not None and float(body["weekly_budget"]) >= 0:
        s["weekly_budget"] = float(body["weekly_budget"])
    save(s)
    return public(s)


async def rules_api(req: Request):
    if req.method == "GET":
        return JSONResponse(public(load()))
    try:
        return JSONResponse(apply(await req.json()))
    except (ValueError, TypeError) as e:
        return JSONResponse({"error": str(e)}, status_code=400)


async def vms_api(_: Request):
    import asyncio
    return JSONResponse({"vms": await asyncio.to_thread(vms)})


async def ledger_api(_: Request):
    s = load()
    return JSONResponse({"ledger": s["ledger"][-50:], **public(s)})


async def routines_api(req: Request):
    """POST {"routine": {...}} creates one; POST {"remove": index} deletes one. Beto's public URL comes from the page."""
    import asyncio
    b = await req.json()
    if isinstance(b.get("remove"), int):
        return JSONResponse(await asyncio.to_thread(remove_routine, b["remove"]))
    url = str(b.get("beto_url") or "")
    if not url.startswith("https://"):  # opened on localhost: use the public address the live stack publishes
        try:
            url = json.loads((Path(__file__).parent / "live/state/live.json").read_text()).get("events", "")
        except (OSError, ValueError):
            url = ""
    if not url.startswith("https://"):
        return JSONResponse({"error": "routines need Beto's public https address"}, status_code=400)
    r = await asyncio.to_thread(new_routine, b.get("routine") or {}, url)
    return JSONResponse(r, status_code=400 if r.get("error") else 200)


routes = [Route("/api/routines", routines_api, methods=["POST"]), Route("/api/rules", rules_api, methods=["GET", "POST"]), Route("/api/vms", vms_api),
          Route("/api/ledger", ledger_api)]


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as d:
        FILE = Path(d) / "office.json"
        apply({"add": "Never buy from Summit Reserve."})
        apply({"limits": {"company": 1200}, "weekly_budget": 500})
        s = load()
        assert s["rules"] == ["Never buy from Summit Reserve."] and s["limits"]["company"] == 1200
        ev = [{"kind": "spend_guard", "decision": "ALLOWED", "amount": 121.97, "payee": "BayMarket"},
              {"kind": "spend_guard", "decision": "ALLOWED", "button": "button Place order", "authorized": 121.97},
              {"kind": "spend_guard", "decision": "ALLOWED", "button": "button Confirm order", "authorized": 121.97},
              {"kind": "spend_guard", "decision": "ALLOWED", "amount": 50.0, "payee": "never pressed"}]
        assert [p["amount"] for p in record_run(ev, "t", "j")] == [121.97]  # counted once; unpressed auth ignored
        assert week_spent() == 121.97 and json.loads(run_env()["DESK_LIMITS"])["company"] == 1200
        assert run_env()["DESK_WEEK_LEFT"] == "378.03"
        assert week_spent(now=time.time() + 8 * 86400) == 0  # next week starts fresh
        assert "Summit Reserve" in rules_md() and "$378.03 left" in rules_md()
        apply({"remove": 0})
        assert load()["rules"] == []
        ev2 = [{"kind": "tool", "name": "browser_click", "t": 10}, {"kind": "tool", "name": "note", "t": 11},
               {"kind": "spend_guard", "decision": "BLOCKED", "t": 12}, {"kind": "kai_decision", "approve": False, "t": 40}]
        record_run(ev2, "restock", "j2", run="r1", instruction="Restock the kitchen")
        st = load()["runs"][-1]
        assert (st["steps"], st["seconds"], st["blocked"], st["declined"]) == (1, 30, 1, 1)
        assert feedback("r1", False, "wrong milk")["feedback"]["note"] == "wrong milk"
        s = load(); s["lessons"] = [{"text": "Buy Oatfield oat milk, not the store brand."}]; save(s)
        assert "Oatfield" in rules_md()
        apply({"forget": 0}); assert load()["lessons"] == []
        mon = datetime(2026, 12, 14, 12, tzinfo=TZ)  # a Monday, ISO week 51, PST = UTC-8
        assert crons({"kind": "weekly", "days": ["MON", "WED"], "time": "09:00"}, mon)[0]["cron"] == "0 17 ? * MON,WED *"
        late = crons({"kind": "weekly", "days": ["TUE"], "time": "20:30", "every": 2, "start": "next"}, mon)[0]
        assert late["cron"] == "30 4 ? * WED *" and late["every_weeks"] == 2 and late["week_offset"] == 0  # Tue 22nd: wk 52
        sun = datetime(2026, 12, 13, 12, tzinfo=TZ)  # a Sunday: "this" Monday is tomorrow, ISO week 51
        assert crons({"kind": "weekly", "days": ["MON"], "time": "09:00", "every": 2}, sun)[0]["week_offset"] == 1
        assert crons({"kind": "once", "date": "2026-12-20", "time": "09:00"}, mon)[0]["cron"] == "0 17 20 12 ? 2026"
        assert crons({"kind": "monthly", "day": 1, "time": "08:00"}, mon)[0]["cron"] == "0 16 1 * ? *"
        assert describe({"kind": "weekly", "days": ["TUE"], "time": "20:30", "every": 2, "start": "next"}) == \
            "Every other week on Tue at 8:30 PM, skipping the next one"
    print("ok")
