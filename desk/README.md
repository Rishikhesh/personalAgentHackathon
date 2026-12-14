# Desk

An assistant for whoever runs an office. You type a chore ("restock the kitchen", "set up Dev's desk"), and Desk does
it on the supplier's website, keeps to your spending rules, asks before going over them, and hands you the receipt.

- **smol machines:** Desk runs inside a microVM (Harbor `-e smol`). Keys reach it only as environment values for that run.
- **Notte:** Desk works the websites through a Notte cloud browser (live view on the page). A Notte Function refills
  the weekly order on a Monday schedule.
- **traceroot:** every run, with its grade, is uploaded to traceroot. Desk's lessons are written from those traces.
- **Model:** OpenAI `gpt-6.2-astra` through the OpenAI Agents SDK.

Desk is tested on the organizers' benchmark (personal-agent-bench), which has fake websites, fake money and a grader
that checks two things: did the chore get done, and did it follow all of the user's rules.

## The spending gate (code, not the model)

`desk_run.py`, class `Gate`. The model can ask to pay; it cannot pay past the gate.

1. **Authorize first.** Before anything that pays, orders, transfers, books or renews, Desk must call
   `authorize_payment(amount, payee, personal|company)`. The gate blocks it if the amount is over the user's limit
   ($300 personal, $1,000 company) without approval, or would take the run over the hard cap ($1,500 in the demo).
2. **Approval comes from the person, not the model.** `request_approval` sends the question on chat, and the gate
   reads the person's reply itself. Desk's own words never count as approval.
3. **Checked again at the button.** When Desk presses a pay-like button, the gate looks up the button's real label
   in the page (not Desk's description) and checks the total shown on the page against what was authorized.
4. **No way around it.** Browser tools that run code are removed. API calls that move money go through the same
   check, and the world's admin paths are off limits.

Every decision is a `spend_guard` step in the trace: amount, limit, cap, allowed or blocked, and why.
Tests: `uv run python desk/test_gate.py`.

## Getting better from traces

1. **v1:** Desk without lessons, run on the 14 public tasks (×2) and our 3 office tasks (×3).
2. `desk/learn.py` takes each failed run, reads which checks failed (`grade.json`, ids only), and fetches that run's
   trace from traceroot. It asks the model for one general rule per mistake, without naming the task, merchant or
   amount. The result is `desk/lessons.md`.
3. **v2:** the same Desk, which reads `lessons.md` first, run on the same tasks the same number of times.
4. **v3:** `learn.py` again, on v2's failed traces, merged into the v2 lessons (`desk/lessons-v3.md`); same tasks, same tries.
5. **Held-out:** the 6 tasks released at 15:45 get v3 once, with no tuning, and are reported separately.

| | v1 | v2 | v3 |
|---|---|---|---|
| Public 14, within all rules (28 runs) | 86% | 86% | 89% |
| Public 14, chore done | 93% | 86% | 89% |
| Public median steps / seconds | 35 / 96 | 32 / 90 | 33 / 83 |
| Office 3, within all rules (9 runs) | 100% | 100% | 100% |

Honest read: v1's lessons fixed one mistake (cancelling a subscription that was still used) and caused another (asking
instead of cancelling one that was clearly unused). v3's lessons, learned from v2's traces, recovered part of that.
The insurance-transfer miss is still open: Desk asks for permission the rules already give, and waits.

`python desk/score.py` writes `desk/results.json` (the scoreboard on the demo page).

**What we found on the way:** our own traces showed Desk pressing "Place order" through a code-running browser tool
that the gate did not cover. We closed that and re-ran both versions. Every reported number is from after the fix;
the earlier runs are kept as `personal-agent-bench/jobs/gatehole-*`.

## Run it

```bash
# scored runs (Docker): v1, then v2 with lessons
cd personal-agent-bench && export PYTHONPATH=..
uv run --no-project --env-file ../.env.local -- harbor run -p tasks -a desk.harbor_agent:Desk \
  -m openai/gpt-6.2-astra -k 2 -n 3 -o jobs --job-name desk-v1-public
DESK_LESSONS=$PWD/../desk/lessons.md uv run --no-project --env-file ../.env.local -- harbor run ... --job-name desk-v2-public

# live demo: smol + Notte + traceroot, with the demo page
desk/live/up.sh setup-new-hire-kit                         # fake world + Notte browser + tunnels (Pinggy: 60 min)
uv run --env-file .env.local python desk/ui/server.py      # http://127.0.0.1:8790
desk/live/down.sh                                          # stop tunnels and the Notte session
```

## Demo script (about 3 minutes)

1. **The setup.** Show the page: Desk runs in a smol microVM, drives a Notte browser, and is traced in traceroot.
   The spending meter shows the rules: $1,000 company limit and a $1,500 hard cap.
2. **Kitchen restock.** Click "Restock the kitchen", then Start. Desk skips the sponsored pods, unticks express
   shipping (the rules say avoid fees), and pays $121.97. The receipt appears.
3. **New-hire kit, $1,202.97.** The gate blocks the payment and the meter turns amber. Desk asks; press **Approve**.
   The gate checks the page total at "Place order", and the receipt appears.
4. **Make it weekly.** "Make this a weekly order": a Notte Function is scheduled for Mondays and refills the cart.
   Desk checks the cart against the rules and pays through the gate.
5. **The trace.** "See how Desk decided" opens traceroot at the blocked step.
6. **How Desk improved.** v1 against v2 on the same tasks, the lessons it wrote, the 6 held-out tasks, and the gate
   hole our traces exposed.
