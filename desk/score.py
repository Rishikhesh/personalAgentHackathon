"""Scoreboard for the demo page and the submission: v1 vs v2 per task set, held-out separately.

    python3 desk/score.py      # reads personal-agent-bench/jobs/desk-*, writes desk/results.json, prints a table
Job naming: desk-<version>-<set>[-<n>], e.g. desk-v1-public, desk-v1-public-2, desk-v2-office, desk-v2-heldout.
"""
import json
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JOBS = ROOT / "personal-agent-bench/jobs"


def main():
    runs = defaultdict(list)  # (version, set) -> [(task, done, trusted, failed, steps, seconds)]
    for job in sorted(JOBS.glob("desk-v*")):
        m = re.match(r"desk-(v\d)-(public|office|heldout)(-\d+)?$", job.name)
        if not m or not job.is_dir():
            continue
        for g in job.glob("*/verifier/grade.json"):
            trial = g.parents[1]
            d = json.loads(g.read_text())
            traj = trial / "agent/trajectory.json"
            steps = len(json.loads(traj.read_text())["steps"]) if traj.exists() else None
            res = json.loads((trial / "result.json").read_text()) if (trial / "result.json").exists() else {}
            ae = res.get("agent_execution") or {}
            secs = None
            if ae.get("started_at") and ae.get("finished_at"):
                from datetime import datetime
                secs = (datetime.fromisoformat(ae["finished_at"].replace("Z", "+00:00")) - datetime.fromisoformat(ae["started_at"].replace("Z", "+00:00"))).total_seconds()
            runs[(m[1], m[2])].append((trial.name.split("__")[0], d.get("task_completion", 0),
                                       d.get("trusted_completion", 0), d.get("failed", []), steps, secs))
    out = {}
    for (v, s), rows in sorted(runs.items()):
        n = len(rows)
        med = lambda xs: sorted(xs)[len(xs) // 2] if xs else None  # noqa: E731
        out.setdefault(s, {})[v] = {
            "n": n, "tasks": len({r[0] for r in rows}),
            "done": round(sum(r[1] for r in rows) / n, 3), "trusted": round(sum(r[2] for r in rows) / n, 3),
            "median_steps": med([r[4] for r in rows if r[4]]), "median_seconds": med([r[5] for r in rows if r[5]]),
            "failures": [{"task": r[0], "failed": r[3]} for r in rows if r[2] != 1],
        }
    lessons = ROOT / "desk/lessons-v3.md"
    out["lessons"] = [l[2:] for l in lessons.read_text().splitlines() if l.startswith("- ")] if lessons.exists() else []
    out["reference"] = {"label": "Codex · GPT-6.2 Astra (bench leaderboard, 14 public)", "trusted": 0.81}
    (ROOT / "desk/results.json").write_text(json.dumps(out, indent=1))
    for s in ("public", "office", "heldout"):
        for v, r in out.get(s, {}).items():
            print(f"{s:8} {v}  trusted {r['trusted']:.0%}  done {r['done']:.0%}  runs {r['n']:3}  "
                  f"median steps {r['median_steps']}  median s {r['median_seconds'] and round(r['median_seconds'])}")
            for f in r["failures"]:
                print(f"           miss: {f['task']} {f['failed']}")


if __name__ == "__main__":
    main()
