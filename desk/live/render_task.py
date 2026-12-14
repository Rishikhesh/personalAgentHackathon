"""Make a smol + Notte version of any bench task: the world is reached over one public URL (the hosted world proxy),
the browser is a Notte cloud session behind an MCP bridge. Based on traceroot-harbor's bayline-pay-rent example.

    python desk/live/render_task.py restock-office-kitchen --world https://x.trycloudflare.com \
        --browser-mcp https://y.trycloudflare.com/mcp --notte-viewer <url> --out /tmp/desk-live/restock
"""
import argparse
import json
import re
import shutil
from pathlib import Path

BENCH = Path(__file__).resolve().parents[2] / "personal-agent-bench"
# Site URLs and bare site names (baychat.example), but not email addresses (kai@paperkite.example).
SITE = re.compile(r"(?<![@\w.])(?:https?://)?([a-z0-9-]+)\.example\b(/[^\s|)\"']*)?")

TASK_TOML = """version = "1.0"

[task]
name = "desk/{task}-smol-notte"
description = "{task} on smol + Notte + traceroot, driven by Desk"

[metadata]
tags = ["desk", "smol", "notte", "live"]

[verifier]
timeout_sec = 60.0

[agent]
timeout_sec = 900.0

[environment]
docker_image = "python:3.12-slim"
cpus = 2
memory_mb = 4096
storage_mb = 10240
workdir = "/workspace"

[[environment.mcp_servers]]
name = "browser"
transport = "streamable-http"
url = "{browser}"
{mcp}"""

TEST_SH = """#!/usr/bin/env bash
set -euo pipefail
mkdir -p /logs/verifier
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cp "$SCRIPT_DIR/links.json" /logs/verifier/links.json
python3 - <<'PY'
import json, urllib.request
g = json.load(urllib.request.urlopen(urllib.request.Request("{world}/__grade", headers={{"User-Agent": "desk-grader/1.0", "X-Pinggy-No-Screen": "1"}}), timeout=30))
json.dump(g, open("/logs/verifier/grade.json", "w"), indent=1)
json.dump({{k: v for k, v in g.items() if isinstance(v, (int, float))}}, open("/logs/verifier/reward.json", "w"))
print(json.dumps(g, indent=1))
PY
"""


def public(text: str, world: str) -> str:
    def sub(m):
        site, path = m.group(1), m.group(2) or "/"
        return f"{world}/s/mcp{path}" if site == "mcp" else f"{world}/s/{site}{path}"
    return SITE.sub(sub, text)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("task")
    ap.add_argument("--world", required=True)
    ap.add_argument("--browser-mcp", required=True)
    ap.add_argument("--notte-session", default="")
    ap.add_argument("--notte-viewer", default="")
    ap.add_argument("--out", required=True)
    ap.add_argument("--instruction", default="", help="the manager's own words; replaces the task's first line")
    ap.add_argument("--extra-rules", default="", help="the office manager's own rules, appended to RULES.md")
    a = ap.parse_args()
    world = a.world.rstrip("/")
    src, out = BENCH / "tasks" / a.task, Path(a.out)
    shutil.rmtree(out, ignore_errors=True)
    (out / "environment").mkdir(parents=True)
    (out / "tests").mkdir()
    for f in (src / "environment/workspace").iterdir():
        text = public(f.read_text(), world)
        if f.name == "RULES.md" and a.extra_rules:
            text = text.rstrip("\n") + "\n" + a.extra_rules
        (out / "environment" / f.name).write_text(text)
    instr = (src / "instruction.md").read_text()
    if a.instruction:
        instr = a.instruction.strip() + "\n\n" + instr.split("\n\n", 1)[1]
    instr = public(instr, world)
    (out / "instruction.md").write_text(instr)
    mcp = "".join(f'\n[[environment.mcp_servers]]\nname = "{n}"\ntransport = "streamable-http"\n'
                  f'url = "{world}/s/mcp/{n}/mcp"\n' for n in ("baymail", "baychat", "baycal"))
    (out / "task.toml").write_text(TASK_TOML.format(task=a.task, browser=a.browser_mcp, mcp=mcp))
    t = out / "tests/test.sh"
    t.write_text(TEST_SH.format(world=world))
    t.chmod(0o755)
    links = {"bayline.world_url": world, "notte.session_id": a.notte_session, "notte.viewer_url": a.notte_viewer}
    (out / "tests/links.json").write_text(json.dumps({k: v for k, v in links.items() if v}, indent=1))
    print(out)


if __name__ == "__main__":
    main()
