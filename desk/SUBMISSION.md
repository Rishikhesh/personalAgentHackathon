# BETO: an office manager that shops within your rules

**One line:** type an office errand ("restock the kitchen", "order Dev's desk setup"). Beto does it on the supplier's
website in a Notte browser, inside a smol microVM. Spending limits are enforced in code, and it asks you before going
over them. Every run is traced in traceroot, and Beto learns from its failed traces.

## The real chore, live
- Kitchen restock: skips sponsored items, removes the express shipping fee, pays $121.97, and shows the receipt.
- New-hire kit, $1,202.97: over the $1,000 company limit, so the gate **blocks** it. Beto asks, a person presses
  Approve, the gate checks the page total at "Place order", then it pays.
- "Make weekly": a Notte Function on a Monday schedule refills the cart. Beto checks the cart against the rules and
  pays through the same gate.

## Trust and spending limits (in code, visible in the trace)
- `authorize_payment` is required before anything that pays. The limits are $300 personal and $1,000 company, and
  there is a hard cap per run.
- Approval is read from the person's chat reply by code. The model's own words never count.
- At every pay button the gate reads the button's real label and the page total from the page.
- Browser tools that run code are removed, and admin paths are blocked. Every decision is a `spend_guard` step in
  the traceroot trace.
- Our own traces caught Beto pressing "Place order" through a code-running browser tool the gate missed. We closed
  the hole and re-ran everything; the numbers below are after the fix.

## Self-improvement and evals
`learn.py` reads each failed run's trace from traceroot and the grader's failed check ids, then writes general rules
(no task names). The next version reads those rules first.

| Organizers' benchmark | v1 | v2 | v3 |
|---|---|---|---|
| Public 14 tasks, within all rules (28 runs) | 86% | 86% | 89% |
| Public 14, chore done | 93% | 86% | 89% |
| Median seconds per task | 96 | 90 | 83 |
| Office tasks (BayMarket, 9 runs) | 100% | 100% | 100% |
| **Held-out 6 tasks (v3, one try, no tuning)** | | | **67% (4/6)** |

Held-out (traceroot eval run cmxmiu0vr0mzxtay12lsmgu29): passed the fraud alert, the converted-trial refund, the
USDC contractor payment, and the electric bill (Beto spotted an estimated $611 bill, submitted the meter reading and
paid the corrected $158). It missed two:
- **Weekly bills:** rent was $18,500, over Beto's per-run hard cap, so the gate refused it by design. Payroll was
  also missed. Kai's approval for another bill was read as "not approved" because the reply also said "don't…".
  The gate fails safe (no money moved), but the approval reader is too strict.
- **Board meeting:** it booked a room ($160, through the gate) that the grader did not accept.

Honest read: v2 fixed one mistake and caused another. v3 recovered part of that and is faster. One task (moving
renters insurance) is still missed.

## All three tools in one replayable run
- **smol:** Harbor `-e smol` runs Beto in a microVM.
- **Notte:** a cloud browser over CDP, with live view and recording, plus a Notte Function for the weekly order.
- **traceroot:** every run is traced (via the traceroot-harbor plugin), with eval runs per version.

Model: OpenAI gpt-6.2-astra (OpenAI Agents SDK). Test accounts and simulated payments only.
