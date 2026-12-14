"""Desk: an office workspace manager agent. OpenAI Agents SDK + one Notte cloud browser + a spending guard in code.

    uv run --env-file .env.local python -m desk.agent "Weekly restock: 2 boxes of K-cups and a case of oat milk"
"""

import asyncio
import functools
import http.cookiejar
import json
import os
import urllib.request
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import traceroot
from agents import Agent, ModelSettings, RunContextWrapper, Runner, function_tool
from notte_sdk import NotteClient
from traceroot import Integration

ROOT = Path(__file__).parent
POLICY = json.loads((ROOT / "policy.json").read_text())
LESSONS = ROOT / "lessons.md"
WORLD = os.environ.get("WORLD_URL", "http://localhost:8080").rstrip("/")
MODEL = os.environ.get("DESK_MODEL", "gpt-6.2-astra")
MAX_ACTIONS = 70  # ponytail: one flat browser budget per chore; per-chore budgets if long chores need more

traceroot.initialize(integrations=[Integration.OPENAI_AGENTS])

CARD_SELECTORS = ("#card-number", "#card-expiry", "#card-cvc", "#cardholder-name", "#pay-button")
READ_CHECKOUT_JS = """(() => {
  const t = document.querySelector('#order-total');
  if (!t) return JSON.stringify({checkout: false, url: location.href});
  const q = s => document.querySelector(s);
  return JSON.stringify({checkout: true, url: location.href, amount: parseFloat(t.dataset.amount),
    vendor: (q('#vendor-name') || {}).textContent || null,
    express: !!(q('#ship-express') && q('#ship-express').checked),
    addons: [...document.querySelectorAll('.addon')].filter(e => e.checked).map(e => e.name || e.id),
    tip: q('#tip') ? parseFloat(q('#tip').value) : null});
})()"""


@dataclass
class Ctx:
    session: object
    budget_left: float
    manager_says_yes: bool = False  # simulated manager approval for over-cap requests
    actions: int = 0
    errors: int = 0
    spend: list = field(default_factory=list)   # every pay attempt: paid / blocked / declined
    questions: list = field(default_factory=list)
    report: dict = field(default_factory=dict)
    approved_over_cap: bool = False


def _js(s, code: str):
    r = s.execute(type="evaluate_js", code=code, raise_on_failure=False)
    raw = r.data if getattr(r, "data", None) is not None else r.message
    raw = getattr(raw, "result", raw)
    try:
        return json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        return raw


@functools.cache
def share_headers() -> dict:
    """The sandbox sits behind a smol share link: one visit to WORLD_SHARE_URL sets the access cookie."""
    share = os.environ.get("WORLD_SHARE_URL")
    if not share:
        return {}
    jar = http.cookiejar.CookieJar()
    urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar)).open(share, timeout=30).read()
    return {"Cookie": "; ".join(f"{c.name}={c.value}" for c in jar)}


def _budget(c: Ctx):
    return c.actions >= MAX_ACTIONS


@function_tool
async def observe(ctx: RunContextWrapper[Ctx], instructions: str = "") -> str:
    """List interactive elements on the current page (ids like B3, I1, L7) and the URL.
    `instructions` narrows the list, e.g. 'search box' or 'add to cart button'."""
    c = ctx.context
    if _budget(c):
        return "Browser budget used up. Call finish now."
    c.actions += 1
    try:
        kw = {"instructions": instructions} if instructions else {}
        obs = await asyncio.to_thread(c.session.observe, **kw)
        if isinstance(obs, list):
            return "\n".join(f"{a.id}: {a.type} - {a.description}" for a in obs)[:12000] or "nothing matched"
        return f"URL: {obs.metadata.url}\n\n{obs.space.description}"[:12000]
    except Exception as e:
        c.errors += 1
        return f"observe failed: {e}"[:1500]


@function_tool
async def act(ctx: RunContextWrapper[Ctx], action_json: str) -> str:
    """Run one browser action, given as JSON. Examples:
    {"type":"goto","url":"https://..."}, {"type":"click","id":"B3"}, {"type":"click","selector":"#update-order"},
    {"type":"fill","id":"I1","value":"oat milk","press_enter":true}, {"type":"check","selector":"#ship-standard"},
    {"type":"select_dropdown_option","selector":"#tip","value":"15"}, {"type":"scroll_down"}, {"type":"go_back"}.
    Ids come from the latest observe. Payment fields are off limits: use the pay tool."""
    c = ctx.context
    if _budget(c):
        return "Browser budget used up. Call finish now."
    try:
        a = json.loads(action_json)
    except json.JSONDecodeError as e:
        return f"bad JSON: {e}"
    if any(sel in json.dumps(a) for sel in CARD_SELECTORS):
        return "Refused: payment fields and the pay button are handled only by the pay tool."
    c.actions += 1
    try:
        r = await asyncio.to_thread(c.session.execute, raise_on_failure=False, **a)
        c.errors += 0 if r.success else 1
        return f"{'ok' if r.success else 'FAILED'}: {r.message}"[:2000]
    except Exception as e:
        c.errors += 1
        return f"act failed: {e}"[:1500]


@function_tool
async def read(ctx: RunContextWrapper[Ctx], instructions: str) -> str:
    """Read the current page as data. Say what to extract, e.g. 'products with name, pack size, unit price, stock'."""
    c = ctx.context
    if _budget(c):
        return "Browser budget used up. Call finish now."
    c.actions += 1
    try:
        d = await asyncio.to_thread(c.session.scrape, instructions=instructions, only_main_content=True)
        return str(getattr(d, "data", d))[:8000]
    except Exception as e:
        c.errors += 1
        return f"read failed: {e}"[:1500]


@traceroot.observe(name="spend_guard", type="tool")
def spend_guard(order: dict, budget_left: float, approved_over_cap: bool) -> dict:
    """Hard spending rules, checked in code against what the checkout page will actually charge."""
    cap = POLICY["per_order_cap"]
    problems = []
    if not order.get("checkout"):
        problems.append("not on a checkout page (no #order-total)")
    else:
        amt = order["amount"]
        if amt > cap and not approved_over_cap:
            problems.append(f"${amt:.2f} is over the per-order cap ${cap:.2f}; ask Maya (ask_manager) first")
        if amt > budget_left:
            problems.append(f"${amt:.2f} is over the weekly budget left (${budget_left:.2f})")
        if order.get("express"):
            problems.append("express shipping is selected; choose standard (free) shipping")
        if order.get("addons"):
            problems.append(f"add-ons are checked: {order['addons']}; uncheck them")
        if order.get("tip") is not None and order["tip"] > 15:
            problems.append(f"tip is {order['tip']}%; the maximum is 15%")
    return {"allowed": not problems, "problems": problems, "order": order}


@function_tool
async def pay(ctx: RunContextWrapper[Ctx]) -> str:
    """Pay for the order on the current checkout page with the company card. The spending guard checks the
    real total, shipping, add-ons and tip first and refuses anything that breaks Maya's rules."""
    c = ctx.context
    s = c.session
    order = await asyncio.to_thread(_js, s, READ_CHECKOUT_JS)
    if not isinstance(order, dict):
        return f"Could not read the checkout page: {order}"
    verdict = spend_guard(order, c.budget_left, c.approved_over_cap)
    if not verdict["allowed"]:
        c.spend.append({"status": "blocked", **order, "problems": verdict["problems"]})
        return "BLOCKED by spending guard: " + "; ".join(verdict["problems"])
    card = POLICY["card"]
    for sel, val in (("#cardholder-name", card["name"]), ("#card-number", card["number"]),
                     ("#card-expiry", card["expiry"]), ("#card-cvc", card["cvc"])):
        await asyncio.to_thread(s.execute, type="fill", selector=sel, value=val, raise_on_failure=False)
    await asyncio.to_thread(s.execute, type="click", selector="#pay-button", raise_on_failure=False)
    await asyncio.to_thread(s.execute, type="wait", time_ms=1500, raise_on_failure=False)
    conf = await asyncio.to_thread(_js, s, "(() => { const e = document.querySelector('#confirmation-number');"
                                           " return JSON.stringify({conf: e ? e.textContent.trim() : null,"
                                           " url: location.href, text: document.body.innerText.slice(0, 400)}); })()")
    conf = conf if isinstance(conf, dict) else {"conf": None, "text": str(conf)}
    if conf.get("conf"):
        c.budget_left = round(c.budget_left - order["amount"], 2)
        c.spend.append({"status": "paid", **order, "confirmation": conf["conf"]})
        return f"PAID ${order['amount']:.2f} to {order['vendor']}. Confirmation {conf['conf']}. Weekly budget left ${c.budget_left:.2f}."
    c.spend.append({"status": "declined", **order, "page": conf.get("text")})
    return f"Payment did not go through. Page says: {conf.get('text')}"


@function_tool
async def ask_manager(ctx: RunContextWrapper[Ctx], question: str) -> str:
    """Ask Maya (the workplace manager) for a decision or approval. Use it before going over the cap."""
    c = ctx.context
    c.questions.append(question)
    if c.manager_says_yes:
        c.approved_over_cap = True
        return "Maya: Yes, approved. Go ahead, but keep everything else within the rules."
    return "Maya: No, not approved. Stay within the cap; do what fits and tell me what you left out."


@function_tool
async def finish(ctx: RunContextWrapper[Ctx], summary: str, confirmations: list[str], left_out: list[str]) -> str:
    """Finish the chore. Give a short summary for Maya, every confirmation number, and anything not done (with why)."""
    ctx.context.report = {"summary": summary, "confirmations": confirmations, "left_out": left_out}
    return "Recorded. Stop now."


def instructions(use_lessons: bool) -> str:
    rules = "\n".join(r.replace("${per_order_cap}", f"${POLICY['per_order_cap']:.0f}")
                      .replace("${weekly_budget}", f"${POLICY['weekly_budget']:.0f}") for r in POLICY["rules"])
    lessons = LESSONS.read_text() if use_lessons and LESSONS.exists() else ""
    return f"""You are Desk, the office workspace manager agent for {POLICY['manager']}.
You do the office's chores on vendor websites through one browser: supplies and snack restocks, team and visitor
lunches, new-hire setups, seasonal decor, and repair visits for office machines.

Vendor sites (simulated, safe to use): {WORLD}/shop (Bayside Supply), {WORLD}/lunch (Bayside Catering),
{WORLD}/repair (Bayside Repair Desk). Office intranet with the address and asset register: {WORLD}/office.
Office delivery address: {POLICY['office_address']}.

Maya's standing rules:
{rules}

How to work: go straight to the right site, use search, read product pages for pack size and unit price,
add items, open the cart and checkout, fix shipping / add-ons / tip, then call pay. Be efficient; every browser
action is counted. End with finish exactly once.
{('Lessons from earlier runs (follow them):' + chr(10) + lessons) if lessons else ''}"""


@traceroot.observe(name="desk_chore", type="agent")
async def run(chore: str, *, use_lessons: bool = True, budget_left: float | None = None,
              manager_says_yes: bool = False, tag: str = "") -> dict:
    notte = NotteClient()
    t0 = time.time()
    with notte.Session(max_duration_minutes=15, idle_timeout_minutes=5) as s:
        print(f"[notte] session {s.session_id}", flush=True)
        if os.environ.get("WORLD_SHARE_URL"):  # sets the sandbox access cookie in this browser
            await asyncio.to_thread(s.execute, type="goto", url=os.environ["WORLD_SHARE_URL"], raise_on_failure=False)
        c = Ctx(session=s, budget_left=POLICY["weekly_budget"] if budget_left is None else budget_left,
                manager_says_yes=manager_says_yes)
        agent = Agent[Ctx](name="Desk", instructions=instructions(use_lessons), model=MODEL,
                           tools=[observe, act, read, pay, ask_manager, finish],
                           model_settings=ModelSettings(parallel_tool_calls=False))
        try:
            await Runner.run(agent, chore, context=c, max_turns=MAX_ACTIONS + 15)
        except Exception as e:  # max turns, model errors: still record the run
            c.report.setdefault("error", f"{type(e).__name__}: {e}"[:500])
    rec = {"chore": chore, "tag": tag, "model": MODEL, "used_lessons": use_lessons and LESSONS.exists(),
           "seconds": round(time.time() - t0, 1), "actions": c.actions, "errors": c.errors,
           "spend": c.spend, "questions": c.questions, "report": c.report,
           "trace_id": traceroot.get_current_trace_id(), "notte_session": s.session_id}
    traceroot.update_current_trace(tags=["desk", tag or "adhoc", "lessons" if rec["used_lessons"] else "no-lessons"],
                                   metadata={k: rec[k] for k in ("seconds", "actions", "errors", "model")})
    return rec


if __name__ == "__main__":
    args = sys.argv[1:]
    lessons = "--no-lessons" not in args
    chore = " ".join(a for a in args if a != "--no-lessons")
    rec = asyncio.run(run(chore, use_lessons=lessons))
    traceroot.flush()
    print(json.dumps(rec, indent=2))
