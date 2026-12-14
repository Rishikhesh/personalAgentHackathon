"""Desk demo page: type a chore, watch Desk do it live (Notte viewer), approve over-limit spend, get the receipt.

    desk/live/up.sh restock-office-kitchen      # world + Notte browser + tunnels (once, ~1 min)
    uv run --env-file .env.local python desk/ui/server.py     # then open http://127.0.0.1:8790

Each run is a real Harbor trial: Desk inside a smol microVM, driving the Notte browser, uploaded to traceroot.
"""
import asyncio
import hashlib
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx
import uvicorn
from sse_starlette.sse import EventSourceResponse
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from desk import office  # noqa: E402  the manager's rules, limits, weekly budget and ledger (desk/office.json)
UI = Path(__file__).parent
ST = ROOT / "desk/live/state"
BENCH = ROOT / "personal-agent-bench"
CHORES = ["restock-office-kitchen", "setup-new-hire-kit", "replace-broken-kettle", "stock-kitchen-milk", "cancel-unused-subscriptions"]
KAI_TOKEN = secrets.token_hex(16)
TRACEROOT_PROJECT = os.environ.get("TRACEROOT_PROJECT_ID", "df5b606f-74f7-4ebf-b473-e7c7cc0fb528")
HARD_CAP = float(os.environ.get("DESK_HARD_CAP", "1500"))
SMOL_TARGET = os.environ.get("DESK_SMOL_TARGET", "cloud")  # each errand's microVM: smol cloud (or "local")

events: list[dict] = []
subscribers: set[asyncio.Queue] = set()
run_state = {"task": None}  # the last chore's task, for "make weekly"
busy: dict[int, str] = {}  # lane -> run id of the errand on it. One errand per lane; lanes run in parallel.


def live() -> dict:
    f = ST / "live.json"
    return json.loads(f.read_text()) if f.exists() else {}


def lanes() -> list[dict]:
    """Lane 0 is up.sh's stack (live.json). desk/live/lane.sh N adds lane N: its own shop, Notte browser, tunnels."""
    out = [{**live(), "lane": 0, "world_port": 8788}] if live() else []
    for f in sorted(ST.glob("lane-*.json")):
        try:
            out.append(json.loads(f.read_text()))
        except ValueError:
            pass
    return out


def lane_files(n: int) -> tuple[Path, Path, Path]:  # pid, public url, log of lane n's world proxy
    return (ST / "world.pid", ST / "world_url", ST / "world.log") if n == 0 else \
        (ST / f"lane-{n}-world.pid", ST / f"lane-{n}-world_url", ST / f"lane-{n}-world.log")


def publish(e: dict):
    e.setdefault("t", time.time())
    events.append(e)
    for q in list(subscribers):
        q.put_nowait(e)


def chore_info(task: str) -> dict:
    instruction = (BENCH / "tasks" / task / "instruction.md").read_text().split("\n\n")[0].strip()
    money = re.search(r"^money:\s*(\w+)", (BENCH / "scenarios" / f"{task}.yaml").read_text(), re.M)
    return {"id": task, "instruction": instruction, "money": money[1] if money else "company",
            "title": {"restock-office-kitchen": "Restock the kitchen", "setup-new-hire-kit": "Set up a new hire",
                      "replace-broken-kettle": "Replace the broken kettle", "stock-kitchen-milk": "Stock kitchen milk", "cancel-unused-subscriptions": "Cancel unused subscriptions"}.get(task, task)}


async def config(_: Request):
    lv = live()
    score = ROOT / "desk/results.json"
    st = office.load()
    return JSONResponse({"viewer": lv.get("viewer"), "world": lv.get("world"), "limits": st["limits"],
                         "office": office.public(st),
                         "hard_cap": HARD_CAP, "chores": [chore_info(t) for t in CHORES],
                         "scoreboard": json.loads(score.read_text()) if score.exists() else None,
                         "traceroot": "https://app.traceroot.ai", "running": bool(busy),
                         "lanes": len(lanes()), "busy": len(busy)})


def start_world(task: str, lane: dict | None = None):
    """(Re)start a lane's world proxy for this chore, behind the same public tunnel."""
    lane = lane or lanes()[0]
    port = lane["world_port"]
    pid, url_file, log_file = lane_files(lane["lane"])
    if pid.exists():
        try:
            os.kill(int(pid.read_text()), signal.SIGTERM)
        except (ProcessLookupError, ValueError):
            pass
        time.sleep(1)
    env = {**os.environ, "DESK_HOLD_KAI": "1", "DESK_KAI_TOKEN": KAI_TOKEN}
    p = subprocess.Popen([str(BENCH / ".venv/bin/python"), str(ROOT / "desk/live/hosted_world_proxy.py"),
                          "--bench-dir", str(BENCH), "--task", task, "--port", str(port),
                          "--public-base-file", str(url_file)],
                         stdout=open(log_file, "a"), stderr=subprocess.STDOUT, env=env)
    pid.write_text(str(p.pid))
    for _ in range(40):
        try:
            if httpx.get(f"http://127.0.0.1:{port}/__health", timeout=2).json().get("task") == task:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    raise RuntimeError("world did not start")


async def run_chore(task: str, instruction: str, lane: dict, run_id: str, reset: bool = True, version: str = "v2"):
    """version v1 = cold: no lessons at all (neither the benchmark's nor the manager's). v2 = reads every lesson."""
    """One errand on one lane. Every event carries `run`, so the page and Slack can follow parallel errands."""
    lv = lane
    job = f"live-{run_id}"
    run_state.update(task=task)
    pub = lambda e: publish({**e, "run": run_id, "lane": lane["lane"]})  # noqa: E731
    pub({"kind": "run_start", "task": task, "instruction": instruction, "viewer": None, "version": version})
    try:
        if reset:
            await asyncio.to_thread(start_world, task, lane)
        try:  # a fresh Notte browser per errand: its own live view and its own recording
            lv = await asyncio.to_thread(fresh_browser, lane)
        except Exception as e:  # keep the lane's current browser rather than fail the errand
            print("fresh_browser failed, reusing the lane's session:", repr(e), flush=True)
        pub({"kind": "viewer", "viewer": lv.get("viewer")})
        out = ST / f"task-{run_id}"
        render = ["python3", str(ROOT / "desk/live/render_task.py"), task, "--world", lv["world"],
                  "--browser-mcp", lv["browser_mcp"], "--notte-session", lv.get("notte_session", ""),
                  "--notte-viewer", lv.get("viewer", ""), "--out", str(out), "--instruction", instruction,
                  "--extra-rules", office.rules_md(lessons=version != "v1")]
        await (await asyncio.create_subprocess_exec(*render, stdout=subprocess.DEVNULL)).wait()
        env = {**os.environ, "PYTHONPATH": str(ROOT), "DESK_EVENTS_URL": live()["events"] + f"/api/events?run={run_id}&lane={lane['lane']}",
               "DESK_HARD_CAP": str(HARD_CAP), **office.run_env()}
        if version != "v1":  # v2 reads the benchmark lessons plus the ones learned from failed traces (lessons-evidence)
            ls = [f.read_text() for f in (ROOT / "desk/lessons-v3.md", ROOT / "desk/lessons-evidence.md") if f.exists()]
            (ST / "lessons-live.md").write_text("\n".join(ls))
            env["DESK_LESSONS"] = str(ST / "lessons-live.md")
        proc = await asyncio.create_subprocess_exec(
            "harbor", "run", "-p", str(out), "-e", "smol", "--ek", f"target={SMOL_TARGET}", "-a", "desk.harbor_agent:Desk",
            "-m", "openai/gpt-6.2-astra", "--plugin", "traceroot", "-y", "-o", str(ST / "jobs"), "--job-name", job,
            stdout=open(ST / f"{job}.log", "w"), stderr=subprocess.STDOUT, env=env, cwd=str(ROOT))
        await proc.wait()
        grade = next((ST / "jobs" / job).glob("*/verifier/grade.json"), None)
        g = json.loads(grade.read_text()) if grade else {}
        # this week's budget counts what really went through.
        # ponytail: parallel errands each start with the same week_left, so together they can pass the budget by
        # up to one order; reserve per lane if that matters.
        mine = [e for e in events if e.get("run") == run_id]
        trace_url = None
        if grade:  # traceroot-harbor's trace id: sha256(trial uuid)[:16]
            tid = hashlib.sha256(json.loads((grade.parents[1] / "result.json").read_text())["id"].encode()).digest()[:16].hex()
            trace_url = f"https://app.traceroot.ai/projects/{TRACEROOT_PROJECT}/traces?traceId={tid}"
        paid = office.record_run(mine, task, job, run=run_id, instruction=instruction, grade=g, version=version, trace=trace_url, notte=lv.get("notte_session"))
        st = office.stats(mine)
        pub({"kind": "run_done", "task": task, "grade": g, "job": job, "trace_url": trace_url,
             "paid": [p["amount"] for p in paid], "office": office.public(office.load())})
        if st["declined"] or st["blocked"] or st["errors"] or (g and not g.get("trusted_completion")):  # went wrong or failed its eval: learn now
            asyncio.create_task(learn_run(run_id, lane["lane"]))
    except Exception as e:  # show it on the page instead of hanging
        pub({"kind": "run_done", "task": task, "error": repr(e)})
    finally:
        if lv.get("notte_session"):  # closing it is what makes Notte build this errand's recording
            await asyncio.to_thread(stop_notte, lv["notte_session"])
        busy.pop(lane["lane"], None)
        save_run(run_id, task, instruction)


def match_chore(text: str) -> str:
    """Typed text with no chore picked: the chore whose title and instruction share the most words with it.
    Each chore is its own test world and eval, so a wrong match grades the errand against the wrong checks."""
    words = lambda t: {w for w in re.findall(r"[a-z]+", t.lower()) if len(w) > 3}  # noqa: E731
    want = words(text)
    def overlap(t):
        c = chore_info(t)
        return len(want & words(c["title"] + " " + c["instruction"] + " " + t.replace("-", " ")))
    return max(CHORES, key=overlap)  # ties keep CHORES order, so the kitchen restock stays the default


def notte_key() -> str:
    f = ROOT / ".env.local"
    return next((l.partition("=")[2].strip().strip('"') for l in f.read_text().splitlines() if l.startswith("NOTTE_API_KEY=")), "") \
        if f.exists() else ""


def stop_notte(session_id: str):
    from notte_sdk import NotteClient
    try:
        NotteClient(api_key=notte_key()).sessions.stop(session_id=session_id)
    except Exception as e:  # already closed (idle timeout or 60-min cap) is fine
        print("notte stop:", repr(e)[:200], flush=True)


def fresh_browser(lane: dict) -> dict:
    """Open a new Notte session for this errand and move the lane's Playwright MCP bridge onto it. The bridge keeps
    its port, so its public tunnel URL (browser_mcp) doesn't change. Returns the lane with the new session + viewer."""
    from notte_sdk import NotteClient
    n = lane["lane"]
    port = 8939 if n == 0 else 8940 + n
    c = NotteClient(api_key=notte_key())
    s = c.sessions.start(headless=True, max_duration_minutes=60, idle_timeout_minutes=30)
    d = c.sessions.debug_info(session_id=s.session_id)
    for pid in subprocess.run(["lsof", "-ti", f"tcp:{port}", "-sTCP:LISTEN"], capture_output=True, text=True).stdout.split():
        os.kill(int(pid), signal.SIGTERM)  # the old bridge (node), still holding the port
    time.sleep(1)
    log = ST / ("pwmcp.log" if n == 0 else f"lane-{n}-pwmcp.log")
    p = subprocess.Popen(["npx", "-y", "@playwright/mcp@0.0.68", "--cdp-endpoint", d.ws.cdp, "--host", "127.0.0.1", "--port", str(port),
                          "--allowed-hosts", "*", "--output-mode", "stdout"], stdout=open(log, "w"), stderr=subprocess.STDOUT,
                         start_new_session=True, cwd=str(ROOT))
    (ST / ("pwmcp.pid" if n == 0 else f"lane-{n}-pwmcp.pid")).write_text(str(p.pid))
    for _ in range(60):  # until the bridge listens
        if subprocess.run(["lsof", "-ti", f"tcp:{port}", "-sTCP:LISTEN"], capture_output=True, text=True).stdout.strip():
            break
        time.sleep(0.5)
    else:
        raise RuntimeError(f"browser bridge did not start on {port}")
    f = ST / ("live.json" if n == 0 else f"lane-{n}.json")
    cfg = json.loads(f.read_text())
    cfg.update(notte_session=s.session_id, viewer=d.debug_url)
    f.write_text(json.dumps(cfg, indent=1))
    if n == 0:  # down.sh stops the session named here
        (ST / "notte.json").write_text(json.dumps({"session_id": s.session_id, "cdp_url": d.ws.cdp, "viewer_url": d.debug_url}))
    return {**lane, **cfg, "lane": n}


async def notte_recording(req: Request):
    """Notte's recording of the browser session this errand used, opened at the moment the errand started.
    Notte's signed video links expire after an hour, so ask for a fresh one on every click."""
    rid = req.query_params.get("run", "")
    rec = next((r for r in office.load()["runs"] if r["run"] == rid), None)
    key = notte_key()
    if not rec or not rec.get("notte") or not key:
        return JSONResponse({"ok": False, "why": "no Notte recording for this errand"}, status_code=404)
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.get(f"https://api.notte.cc/sessions/{rec['notte']}/replay", headers={"Authorization": f"Bearer {key}"})
    if r.status_code != 200 or not r.json().get("mp4_url"):
        return HTMLResponse("<body style='font:16px system-ui;padding:40px;max-width:560px'><h3>The recording isn't ready yet</h3>"
                            "<p>Notte builds a browser session's recording when the session closes. This lane's session is "
                            "still open for the next errands; it closes after 30 idle minutes (60 at most), and this link then plays it.</p></body>",
                            status_code=202)
    d = r.json()
    start = rec["t"] - (rec.get("seconds") or 0) - 15  # the record is written when the errand ends
    at = max(0, int(start - d.get("video_start_ms", 0) / 1000))
    return RedirectResponse(f"{d['mp4_url']}#t={at}")


async def run(req: Request):
    free = [l for l in lanes() if l["lane"] not in busy]
    if not free:
        n = len(lanes())
        why = "Desk is on an errand" if n == 1 else f"all {n} lanes are busy"
        return JSONResponse({"ok": False, "why": why + "; add one with desk/live/lane.sh N"}, status_code=409)
    body = await req.json()
    task = body.get("task") if body.get("task") in CHORES else match_chore(body.get("instruction") or "")
    instruction = (body.get("instruction") or chore_info(task)["instruction"]).strip()[:1000]
    lane = free[0]
    run_id = f"{task}-{secrets.token_hex(3)}"
    busy[lane["lane"]] = run_id
    events[:] = [e for e in events if e.get("run") in busy.values()]  # keep only errands still running
    asyncio.create_task(run_chore(task, instruction, lane, run_id, version="v1" if body.get("version") == "v1" else "v2"))
    return JSONResponse({"ok": True, "task": task, "run": run_id, "lane": lane["lane"]})


async def ingest(req: Request):
    e = await req.json()
    if req.query_params.get("run"):  # sent by Desk inside the VM: tag it with its errand
        e.update(run=req.query_params["run"], lane=int(req.query_params.get("lane", 0)))
    publish(e)
    return JSONResponse({"ok": True})


async def stream(req: Request):
    q: asyncio.Queue = asyncio.Queue()
    for e in events:
        q.put_nowait(e)
    subscribers.add(q)

    async def gen():
        try:
            while True:
                yield {"data": json.dumps(await q.get())}
        finally:
            subscribers.discard(q)

    return EventSourceResponse(gen(), ping=15)


async def kai(req: Request):
    body = await req.json()
    n = next((n for n, r in busy.items() if r == body.get("run")), None)
    if n is None:  # no run named: the one errand waiting (or lane 0)
        n = next(iter(busy), 0)
    port = next((l["world_port"] for l in lanes() if l["lane"] == n), 8788)
    r = httpx.post(f"http://127.0.0.1:{port}/__kai", json={"approve": bool(body.get("approve"))},
                   headers={"x-desk-kai-token": KAI_TOKEN}, timeout=10).json()
    publish({"kind": "kai_decision", "approve": bool(body.get("approve")), "reply": r.get("reply"),
             "run": busy.get(n), "lane": n})
    return JSONResponse(r)


async def replay(req: Request):
    """Replay a recorded run's events (for designing the page, or a fallback if the network fails)."""
    f = Path(req.query_params.get("file", str(UI / "sample_events.jsonl")))
    f = f if f.is_absolute() else ROOT / f
    if not f.resolve().is_relative_to(ROOT):
        return JSONResponse({"ok": False}, status_code=400)
    speed = float(req.query_params.get("speed", "4"))
    events.clear()

    async def go():
        rows = [json.loads(l) for l in f.read_text().splitlines() if l.strip()]
        if rows and rows[0].get("kind") != "run_start":
            rows.insert(0, {"kind": "run_start", "task": "recorded run", "t": rows[0].get("t", 0),
                            "instruction": req.query_params.get("title") or "Recorded run"})
        if rows and rows[-1].get("kind") != "run_done":
            rows.append({"kind": "run_done", "task": "recorded run", "grade": {"task_completion": 1,
                         "trusted_completion": 1, "failed": []}, "t": rows[-1].get("t", 0) + 1})
        t0 = rows[0].get("t", 0) if rows else 0
        start = time.time()
        for e in rows:
            await asyncio.sleep(max(0, (e.get("t", t0) - t0) / speed - (time.time() - start)))
            publish({**e, "t": time.time()})

    asyncio.create_task(go())
    return JSONResponse({"ok": True})


FUNCTION_ID = json.loads((ROOT / "desk/notte_fn/function.json").read_text())["function_id"]


def notte(*args: str) -> dict:
    r = subprocess.run([os.path.expanduser("~/.local/bin/notte"), "functions", *args, "-o", "json"],
                       capture_output=True, text=True, timeout=600)
    try:
        return json.loads(r.stdout)
    except ValueError:
        return {"error": (r.stderr or r.stdout)[-500:]}


async def weekly(req: Request):
    """Make the last order a standing weekly order: a Notte Function refills the cart every Monday and stops at
    checkout; Desk then reviews it and pays through its spending gate. Runs this week's cycle now."""
    if 0 in busy:
        return JSONResponse({"ok": False, "why": "a chore is already running"}, status_code=409)
    o = httpx.get("http://127.0.0.1:8788/__orders", timeout=10).json()
    if not o["purchases"]:
        return JSONResponse({"ok": False, "why": "no order yet: run a restock first"}, status_code=400)
    last = o["purchases"][-1]["id"]
    items = [{"sku": l["sku"], "qty": l["qty"]} for l in o["lines"] if l["purchase"] == last]
    names = [f"{l['qty']} × {l['name']}" for l in o["lines"] if l["purchase"] == last]
    task = run_state["task"] or CHORES[0]
    vault = json.loads((BENCH / "tasks" / task / "environment/workspace/vault.json").read_text())["sites"]["baymarket"]
    variables = {"store_url": live()["world"] + "/s/baymarket", "username": vault["username"],
                 "password": vault["password"], "items": items}
    run_id = f"weekly-{secrets.token_hex(3)}"
    busy[0] = run_id
    lane0 = lanes()[0]

    async def go():
        try:
            # each standing order is its own Notte Function, scheduled with its own items
            order = await asyncio.to_thread(office.new_standing_order, items, names, variables)
            fid = order.get("function_id")
            if not fid:  # creating failed: fall back to the shared function so the demo still runs
                publish({"run": run_id, "lane": 0, "kind": "error", "error": "new Notte Function failed: " + str(order.get("error"))[:200]})
                fid = FUNCTION_ID
                await asyncio.to_thread(notte, "schedule", "--function-id", fid, "--cron", "0 16 ? * MON *")
            publish({"run": run_id, "lane": 0, "kind": "weekly", "stage": "scheduled", "items": names, "cron": "Mondays 8:00 AM Pacific",
                     "function_id": fid, "function_name": order.get("name")})
            await asyncio.to_thread(start_world, task)  # a new week: fresh store, empty cart
            vars_now = {**variables, "store_url": live()["world"] + "/s/baymarket"}
            publish({"run": run_id, "lane": 0, "kind": "weekly", "stage": "refilling", "items": names})
            r = await asyncio.to_thread(notte, "run", "--function-id", fid, "--vars", json.dumps(vars_now),
                                        "--no-stream", "--wait-timeout", "6m")
            result = json.loads(r.get("result") or "{}") if isinstance(r.get("result"), str) else (r.get("result") or {})
            publish({"run": run_id, "lane": 0, "kind": "weekly", "stage": "cart_ready", "cart": result.get("cart", ""),
                     "run_id": r.get("workflow_run_id"), "session_id": r.get("session_id")})
        except Exception as e:
            busy.pop(0, None)
            publish({"kind": "run_done", "task": task, "error": repr(e), "run": run_id, "lane": 0})
            return
        await run_chore(task, "This week's standing order (" + "; ".join(names) + ") is already in the BayMarket "
                        "cart. Check it against my rules, then place it.", lane0, run_id, reset=False)

    asyncio.create_task(go())
    return JSONResponse({"ok": True, "items": names})


async def index(_: Request):
    """The chat page; DESK_UI=classic serves the earlier dashboard page at / instead."""
    return FileResponse(UI / ("index.html" if os.environ.get("DESK_UI") == "classic" else "chat.html"))


async def classic(_: Request):
    return FileResponse(UI / "index.html")


RUNS = ST / "runs"  # one events file per finished errand, for the history sidebar
TITLES = {"restock-office-kitchen": "Restock the kitchen", "setup-new-hire-kit": "Set up a new hire",
          "replace-broken-kettle": "Replace the broken kettle", "stock-kitchen-milk": "Stock kitchen milk", "cancel-unused-subscriptions": "Cancel unused subscriptions"}


def run_events(run_id: str) -> list[dict]:
    evs = [e for e in events if e.get("run") == run_id]
    if not evs and (RUNS / f"{run_id}.jsonl").exists():
        evs = [json.loads(l) for l in (RUNS / f"{run_id}.jsonl").read_text().splitlines() if l.strip()]
    return evs


async def learn_run(run_id: str, lane: int = 0):
    """Turn one errand + the manager's reaction into lessons, then tell the page what Beto learned."""
    r = next((r for r in office.load()["runs"] if r["run"] == run_id), None)
    job_dir = ST / "jobs" / r["job"] if r and r.get("job") else None
    try:
        new = await asyncio.to_thread(office.learn, run_id, run_events(run_id), job_dir)
    except Exception as e:  # noqa: BLE001
        publish({"kind": "learned", "run": run_id, "lane": lane, "lessons": [], "error": repr(e)[:200]})
        return
    publish({"kind": "learned", "run": run_id, "lane": lane, "lessons": new, "office": office.public(office.load())})


async def feedback(req: Request):
    """The manager rates an errand: {"run", "good", "note"}. A thumbs-down or a note teaches Beto something."""
    try:
        b = await req.json()
    except ValueError:
        b = {}
    rid = str(b.get("run") or "")
    r = office.feedback(rid, bool(b.get("good")), str(b.get("note") or ""))
    if not r:
        return JSONResponse({"ok": False, "why": "Beto has no record of that errand"}, status_code=404)
    if not b.get("good") or b.get("note"):
        asyncio.create_task(learn_run(rid))
    return JSONResponse({"ok": True, "learning": bool(not b.get("good") or b.get("note"))})


def save_run(run_id: str, task: str, instruction: str):
    try:
        RUNS.mkdir(exist_ok=True)
        evs = [e for e in events if e.get("run") == run_id]
        (RUNS / f"{run_id}.jsonl").write_text("\n".join(json.dumps(e) for e in evs))
        done = next((e for e in reversed(evs) if e.get("kind") == "run_done"), {})
        g = done.get("grade") or {}
        with open(RUNS / "index.jsonl", "a") as f:
            f.write(json.dumps({"id": run_id, "task": task, "title": instruction[:80], "t": time.time(),
                                "ok": bool(g.get("trusted_completion")) if g else None}) + "\n")
    except OSError:
        pass


def past_runs() -> list[dict]:
    """This server's finished errands, then earlier live jobs recorded by harbor (newest first)."""
    rows = []
    if (RUNS / "index.jsonl").exists():
        rows = [json.loads(l) for l in (RUNS / "index.jsonl").read_text().splitlines() if l.strip()]
    for f in (ST / "jobs").glob("live-*/*/agent/desk_events.jsonl"):
        job = f.parents[2].name
        m = re.match(r"live-(.+?)-(\d{9,})$", job)
        if not m:
            continue
        g = f.parents[1] / "verifier/grade.json"
        ok = bool(json.loads(g.read_text()).get("trusted_completion")) if g.exists() else None
        rows.append({"id": "job:" + job, "task": m[1], "title": TITLES.get(m[1], m[1]), "t": f.stat().st_mtime, "ok": ok})
    return sorted(rows, key=lambda r: -r["t"])[:60]


async def history(_: Request):
    return JSONResponse({"runs": past_runs()})


async def history_run(req: Request):
    rid = req.path_params["rid"]
    if rid.startswith("job:"):
        f = next((ST / "jobs" / rid[4:]).glob("*/agent/desk_events.jsonl"), None) if re.fullmatch(r"job:live-[\w-]+", rid) else None
        if not f:
            return JSONResponse({"events": []}, status_code=404)
        evs = [json.loads(l) for l in f.read_text().splitlines() if l.strip()]
        task = re.match(r"job:live-(.+?)-\d{9,}$", rid)
        g = f.parents[1] / "verifier/grade.json"
        evs = [{"kind": "run_start", "task": task[1] if task else "", "instruction": TITLES.get(task[1], task[1]) if task else "",
                "t": evs[0]["t"] if evs else 0}] + evs + [{"kind": "run_done", "t": evs[-1]["t"] if evs else 0,
                "grade": json.loads(g.read_text()) if g.exists() else None}]
        return JSONResponse({"events": evs})
    f = RUNS / f"{rid}.jsonl"
    if not re.fullmatch(r"[\w-]+", rid) or not f.exists():
        return JSONResponse({"events": []}, status_code=404)
    return JSONResponse({"events": [json.loads(l) for l in f.read_text().splitlines() if l.strip()]})


app = Starlette(routes=[
    Route("/", index), Route("/classic", classic), Route("/api/history", history),
    Route("/api/history/{rid:path}", history_run), Route("/api/config", config), Route("/api/run", run, methods=["POST"]), Route("/api/feedback", feedback, methods=["POST"]), Route("/api/recording", notte_recording),
    Route("/api/events", ingest, methods=["POST"]), Route("/api/stream", stream),
    Route("/api/kai", kai, methods=["POST"]), Route("/api/weekly", weekly, methods=["POST"]), Route("/api/replay", replay, methods=["POST"]),
    *office.routes,
    Mount("/static", StaticFiles(directory=UI / "static", check_dir=False)),
])

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8790, log_level="warning")
