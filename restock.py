"""Office restock agent: Claude drives one Notte cloud browser to fill a supply cart, stopping before checkout.

    uv run --env-file .env.local restock.py staples "coffee pods x2" "paper towels" "AA batteries"
    uv run --env-file .env.local restock.py staples --no-lessons "coffee pods x2"
"""

import asyncio
import json
import sys
import time
from pathlib import Path

import traceroot
from claude_agent_sdk import ClaudeAgentOptions, create_sdk_mcp_server, query, tool
from notte_sdk import NotteClient
from traceroot import Integration

ROOT = Path(__file__).parent
LESSONS = ROOT / "lessons"
RUNS = ROOT / "runs"
SITES = {
    "staples": "https://www.staples.com",
    "officedepot": "https://www.officedepot.com",
    "walmart": "https://www.walmart.com",
    "quill": "https://www.quill.com",
}
MAX_ACTIONS = 60  # ponytail: hard stop on browser actions; per-site budget if one site needs more

traceroot.initialize(integrations=[Integration.CLAUDE_AGENT_SDK])

PROMPT = """You are the restock agent for an office workspace manager.
Site: {site} ({url}). Requested items, one per line (a trailing "xN" means quantity N):
{items}

Goal: for every item, find a sensible, good-value match on this site and add it to the cart with the right quantity.
Then open the cart and confirm what is in it.

Rules:
- Use only the browser tools. Start with goto {url} or a search URL on it.
- Never sign in, enter an address, enter payment details, or press any checkout / place-order button. Stop at the cart.
- If an item cannot be found or added, skip it and say why; do not loop on it.
- Be efficient: every browser action is counted.
- Finish by calling `done` exactly once.
{lessons}"""


def lessons_for(site: str) -> str:
    f = LESSONS / f"{site}.md"
    return f"\nLessons from earlier runs on this site (follow them):\n{f.read_text()}" if f.exists() else ""


@traceroot.observe(name="restock_run", type="agent")
async def run(site: str, items: list[str], use_lessons: bool = True) -> dict:
    url = SITES[site]
    stats = {"actions": 0, "errors": 0}
    result: dict = {}
    notte = NotteClient()

    with notte.Session(max_duration_minutes=15, idle_timeout_minutes=5) as s:
        print(f"[notte] session {s.session_id}", flush=True)

        def count(ok: bool):
            stats["actions"] += 1
            stats["errors"] += 0 if ok else 1

        def over_budget():
            return stats["actions"] >= MAX_ACTIONS

        @tool("observe", "List the interactive elements on the current page (ids like B3, I1, L7) and the URL. "
              "Optional `instructions` narrows it, e.g. 'search box' or 'add to cart buttons'.",
              {"instructions": str})
        async def observe(args):
            if over_budget():
                return text("Action budget used up. Call done now.")
            try:
                instr = args.get("instructions") or None
                obs = await asyncio.to_thread(s.observe, **({"instructions": instr} if instr else {}))
                count(True)
                if isinstance(obs, list):  # with instructions Notte returns matching actions, not a page
                    return text("\n".join(f"{a.id}: {a.type} - {a.description}" for a in obs)[:12000] or "nothing matched")
                return text(f"URL: {obs.metadata.url}\n\n{obs.space.description}"[:12000])
            except Exception as e:
                count(False)
                return text(f"observe failed: {e}"[:1500])

        @tool("act", "Run one browser action. Examples: {\"type\":\"goto\",\"url\":\"https://...\"}, "
              "{\"type\":\"click\",\"id\":\"B3\"}, {\"type\":\"fill\",\"id\":\"I1\",\"value\":\"coffee pods\",\"press_enter\":true}, "
              "{\"type\":\"select_dropdown_option\",\"id\":\"S2\",\"value\":\"3\"}, {\"type\":\"scroll_down\"}, {\"type\":\"go_back\"}. "
              "Ids come from the latest observe.",
              {"action": str})
        async def act(args):
            if over_budget():
                return text("Action budget used up. Call done now.")
            try:
                a = json.loads(args["action"])
                if any(w in json.dumps(a).lower() for w in ("place order", "place-order", "submit order")):
                    return text("Refused: never place an order.")
                r = await asyncio.to_thread(s.execute, raise_on_failure=False, **a)
                count(r.success)
                return text(f"{'ok' if r.success else 'FAILED'}: {r.message}"[:2000])
            except Exception as e:
                count(False)
                return text(f"act failed: {e}"[:1500])

        @tool("read", "Read the current page as data. `instructions` says what to extract, e.g. "
              "'product names, prices and sizes in the results' or 'cart line items, quantities and subtotal'.",
              {"instructions": str})
        async def read(args):
            if over_budget():
                return text("Action budget used up. Call done now.")
            try:
                d = await asyncio.to_thread(s.scrape, instructions=args["instructions"], only_main_content=True)
                count(True)
                return text(str(getattr(d, "data", d))[:8000])
            except Exception as e:
                count(False)
                return text(f"read failed: {e}"[:1500])

        @tool("done", "Finish. `report` is JSON: {\"items\":[{\"requested\":str,\"product\":str|null,\"unit_price\":number|null,"
              "\"qty\":int,\"in_cart\":bool,\"note\":str}],\"cart_subtotal\":number|null}",
              {"report": str})
        async def done(args):
            try:
                result.update(json.loads(args["report"]))
            except json.JSONDecodeError:
                result["raw_report"] = args["report"]
            return text("Recorded. Stop now.")

        server = create_sdk_mcp_server("browser", tools=[observe, act, read, done])
        options = ClaudeAgentOptions(
            model="sonnet",
            tools=[],
            mcp_servers={"browser": server},
            allowed_tools=[f"mcp__browser__{n}" for n in ("observe", "act", "read", "done")],
            setting_sources=[],
            max_turns=MAX_ACTIONS + 10,
            cwd=str(ROOT),
        )
        prompt = PROMPT.format(site=site, url=url, items="\n".join(f"- {i}" for i in items),
                               lessons=lessons_for(site) if use_lessons else "")
        t0 = time.time()
        async for msg in query(prompt=prompt, options=options):
            if type(msg).__name__ == "AssistantMessage":
                for b in msg.content:
                    if type(b).__name__ == "ToolUseBlock":
                        print(f"  -> {b.name.split('__')[-1]} {json.dumps(b.input)[:160]}", flush=True)
        seconds = round(time.time() - t0, 1)

    record = {
        "site": site, "items": items, "used_lessons": use_lessons and bool(lessons_for(site)),
        "seconds": seconds, **stats, "report": result,
        "trace_id": traceroot.get_current_trace_id(), "notte_session": s.session_id,
    }
    traceroot.update_current_trace(tags=[site, "lessons" if record["used_lessons"] else "no-lessons"],
                                   metadata={k: record[k] for k in ("seconds", "actions", "errors")})
    RUNS.mkdir(exist_ok=True)
    out = RUNS / f"{time.strftime('%Y%m%d-%H%M%S')}-{site}.json"
    out.write_text(json.dumps(record, indent=2))
    print(f"[run] saved {out.name}", flush=True)
    return record


def text(s: str) -> dict:
    return {"content": [{"type": "text", "text": s}]}


if __name__ == "__main__":
    args = sys.argv[1:]
    lessons = "--no-lessons" not in args
    args = [a for a in args if a != "--no-lessons"]
    rec = asyncio.run(run(args[0], args[1:], use_lessons=lessons))
    traceroot.flush()
    print(json.dumps({k: rec[k] for k in ("seconds", "actions", "errors", "report")}, indent=2))
