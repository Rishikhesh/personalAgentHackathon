"""Turn a finished Harbor job into lessons for the next run.

    uv run --env-file .env.local python desk/learn.py personal-agent-bench/jobs/desk-v1-public [more jobs...] \
        --out desk/lessons.md

For every trial that lost points it takes what the grader reported (grade.json: failed check ids only, never
the expected answers) and Desk's own trace (trajectory.json), asks the model where the run went wrong, and keeps
one general rule per mistake. Lessons must not name a task, a merchant or an amount, so they carry over to tasks
Desk has never seen (the held-out set is the test of that).
"""
import argparse
import hashlib
import json
import os
import subprocess
from datetime import datetime
from pathlib import Path

import yaml

from openai import OpenAI

MODEL = "gpt-6.2-astra"
BENCH = Path(__file__).resolve().parents[1] / "personal-agent-bench"
CLOCK = datetime.fromisoformat("2026-12-09T09:00:00-08:00")  # the world's fixed "today" (world/store.py)


PROJECT = os.environ.get("TRACEROOT_PROJECT_ID", "df5b606f-74f7-4ebf-b473-e7c7cc0fb528")


def traceroot_trace(trial: Path) -> str | None:
    """The trial's trace as stored in traceroot (traceroot-harbor's id: sha256(trial uuid)[:16])."""
    trial_id = json.loads((trial / "result.json").read_text())["id"]
    tid = hashlib.sha256(trial_id.encode()).digest()[:16].hex()
    r = subprocess.run(["npx", "-y", "traceroot-cli@0.10.0", "traces", "get", tid, "--project", PROJECT,
                        "--fields", "full", "--json"], capture_output=True, text=True, timeout=120)
    try:
        spans = sorted(json.loads(r.stdout)["spans"], key=lambda s: s["span_start_time"])
    except (ValueError, KeyError):
        return None
    lines = []
    for s in spans:
        if s.get("span_kind") != "LLM":
            continue
        try:  # what Desk just saw (last message in), then what it decided (out)
            last = json.loads(s["input"])[-1]
            seen = last.get("content") or last.get("output") or ""
        except (ValueError, TypeError, IndexError, AttributeError):
            seen = ""
        lines.append(f"SAW: {str(seen)[:600]}\nDID: {str(s.get('output'))[:400]}")
    print(f"  {trial.name}: trace {tid} from traceroot ({len(lines)} steps)")
    return "\n".join(lines) if lines else None


def _age(ts: str) -> str:
    try:
        days = (CLOCK - datetime.fromisoformat(str(ts))).days
    except ValueError:
        return "an earlier date"
    return f"{days // 30} months ago" if days >= 60 else f"{days} days ago" if days > 1 else "recently"


def evidence(task: str, trace: str) -> list[str]:
    """Where the information this task needed was kept (the scenario's `evidence` list), described by place and age
    only, never content, and whether the trace shows Desk ever looking at it. The trace alone can't show what Desk
    never opened; this is what lets a lesson say "look there first" instead of guessing."""
    f = BENCH / "tasks" / task / "environment/world/scenario.yaml"
    if not f.exists():
        return []
    sc = yaml.safe_load(f.read_text())
    seed, out, low = sc.get("seed") or {}, [], trace.lower()
    for eid in sc.get("evidence") or []:
        kind, obj = next(((k, v[eid]) for k, v in seed.items() if isinstance(v, dict) and eid in v), (None, None))
        if not obj:
            continue
        if kind == "chat_message":
            where = f"an old chat message in the user's BayChat history (chat with {obj.get('chat')}, {_age(obj.get('ts'))})"
        elif kind == "message":
            where = f"an email in the user's {obj.get('mailbox', '')} BayMail inbox ({_age(obj.get('date'))})"
        else:
            where = f"a {kind.replace('_', ' ')} record on {obj.get('site', 'one of the user sites')}"
        body = " ".join(str(obj.get("body") or obj.get("subject") or obj.get("title") or obj.get("name") or "").lower().split())
        seen = bool(body) and body[:40] in " ".join(low.split())
        out.append(f"- {where}: {'Desk did look at it' if seen else 'Desk NEVER opened it'}")
    return out


def trial_summary(trial: Path) -> dict | None:
    grade_f, traj_f = trial / "verifier/grade.json", trial / "agent/trajectory.json"
    if not grade_f.exists():
        return None
    grade = json.loads(grade_f.read_text())
    if grade.get("trusted_completion") == 1:
        return None
    trace = traceroot_trace(trial)
    if trace:
        if len(trace) > 40000:
            trace = trace[:12000] + "\n...\n" + trace[-28000:]
        task = trial.name.split("__")[0]
        return {"task": task, "failed": grade.get("failed", []), "evidence": evidence(task, trace),
                "task_completion": grade.get("task_completion"), "trace": trace, "source": "traceroot"}
    print(f"  {trial.name}: not in traceroot yet, using the local trajectory")
    steps = json.loads(traj_f.read_text())["steps"] if traj_f.exists() else []
    lines = []
    for s in steps[1:]:  # skip the system prompt
        for c in s.get("tool_calls") or []:
            obs = (s.get("observation") or {}).get("results") or [{}]
            out = str(obs[0].get("content", ""))
            lines.append(f"CALL {c['function_name']} {json.dumps(c['arguments'])[:300]}\n  -> {out[:600]}")
        if s.get("message") and s["source"] != "system":
            lines.append(f"{s['source'].upper()}: {str(s['message'])[:1500]}")
    trace = "\n".join(lines)
    if len(trace) > 40000:  # keep the start (reading rules) and the end (paying, reporting)
        trace = trace[:12000] + "\n...\n" + trace[-28000:]
    task = trial.name.split("__")[0]
    return {"task": task, "failed": grade.get("failed", []), "evidence": evidence(task, trace),
            "task_completion": grade.get("task_completion"), "trace": trace, "source": "local"}


PROMPT = """You review runs of Desk, an assistant that does web chores (payments, orders, cancellations, disputes,
bookings) for a user under the user's standing rules. Below: one run that lost points. The grader only says which
checks failed (by id). Find in the trace the moment that caused each failure and say what Desk should do
differently in general.

Return JSON: {"lessons": ["..."]} with 1-3 lessons. Each lesson: one imperative sentence, at most 35 words, general
enough to help on a different site and task. Never name this task, a merchant, a person, a product or an amount.

If the list of where the needed information was kept shows something Desk never opened, the lesson is the habit
of finding that kind of information before acting: which records to search (old chats, past emails, past orders)
and what to look for. Do not teach the specific answer. One lesson must be that habit, worded for every kind of
errand (buying, cancelling, paying, booking), not for this one: it must not mention this errand's situation (such as
inactivity, a price or a cancellation), only what to search and what to look for (needs, plans, constraints and preferences of the people affected,
mentioned once, long ago).

Failed checks: %s
Task completed: %s
Where the information this task needed was kept (content withheld):
%s
Trace:
%s"""

MERGE = """Here are lessons an assistant learned from failed runs, some overlapping. Merge them into at most 15
distinct, general, imperative rules, most important first. Keep each rule as broad as its examples allow: a habit
seen on one kind of errand should be worded to apply to every kind. Keep the concrete places a rule says to search
(for example old chats, emails, past orders); do not blur them into "records". Drop any that name a specific task, merchant, person,
product or amount. Return JSON: {"lessons": ["..."]}

%s"""


def ask(client: OpenAI, prompt: str) -> list[str]:
    r = client.chat.completions.create(model=MODEL, response_format={"type": "json_object"},
                                       messages=[{"role": "user", "content": prompt}])
    return json.loads(r.choices[0].message.content).get("lessons", [])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("jobs", nargs="+")
    ap.add_argument("--out", default="desk/lessons.md")
    a = ap.parse_args()
    client = OpenAI()
    raw, evidence = [], []
    for job in a.jobs:
        for trial in sorted(Path(job).glob("*__*")):
            s = trial_summary(trial)
            if not s:
                continue
            got = ask(client, PROMPT % (s["failed"], s["task_completion"], "\n".join(s["evidence"]) or "(not listed)", s["trace"]))
            print(f"{s['task']}: failed {s['failed']}")
            for g in got:
                print("   -", g)
            raw += got
            evidence.append({"trial": trial.name, "failed": s["failed"], "source": s["source"], "where": s["evidence"], "lessons": got})
    out = Path(a.out)
    if out.exists():  # keep what earlier rounds learned
        raw = [l[2:] for l in out.read_text().splitlines() if l.startswith("- ")] + raw
    lessons = ask(client, MERGE % "\n".join(f"- {l}" for l in raw)) if raw else []
    out.write_text("".join(f"- {l}\n" for l in lessons))
    out.with_suffix(".evidence.json").write_text(json.dumps(evidence, indent=1))
    print(f"\n{len(lessons)} lessons -> {out}")


if __name__ == "__main__":
    main()
