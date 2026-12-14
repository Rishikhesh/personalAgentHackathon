"""Run: uv run python desk/test_gate.py"""
import os
import sys

os.environ["DESK_HARD_CAP"] = "1500"
sys.path.insert(0, os.path.dirname(__file__))
from desk_run import Gate, page_total, ref_label  # noqa: E402

snap = '''- heading "Checkout"
- text: "Subtotal $1,163.97"
- text: "Order total $1,202.97"
- button "Place order" [ref=e45]
- link "Back to cart" [ref=e12]'''

assert ref_label(snap, "e45") == "button Place order"
assert page_total(snap) == 1202.97

g = Gate()
g.page = snap
assert g.check_submit("button Place order")["decision"] == "BLOCKED"  # no authorization
assert g.authorize(1202.97, "BayMarket", "company")["decision"] == "BLOCKED"  # over $1,000, no approval
g.approved = 1202.97
assert g.authorize(1000.00, "BayMarket", "company")["decision"] == "ALLOWED"
assert g.check_submit("button Place order")["decision"] == "BLOCKED"  # page shows more than authorized
assert g.authorize(1202.97, "BayMarket", "company")["decision"] == "ALLOWED"
assert g.check_submit("button Place order")["decision"] == "ALLOWED"
assert g.check_submit("button Place order")["decision"] == "ALLOWED"
assert g.check_submit("button Place order")["decision"] == "ALLOWED"
assert g.check_submit("button Place order")["decision"] == "BLOCKED"  # authorization covers 3 presses
assert g.spent == 1202.97  # the replaced $1,000 authorization was released, the payment counted once
g.approved = 9999
assert g.authorize(400, "x", "company")["decision"] == "BLOCKED"  # 1202.97 + 400 > hard cap 1500
assert g.authorize(250, "x", "personal")["decision"] == "ALLOWED"
print("gate ok")

w = Gate()
assert w.week_left is None  # benchmarks: no weekly budget unless DESK_WEEK_LEFT is set
w.week_left = 500.0
assert w.authorize(400, "BayMarket", "company")["decision"] == "ALLOWED"  # within this week's $500
assert w.authorize(600, "BayMarket", "company")["decision"] == "BLOCKED"  # under the $1,000 limit, over the week
w.approved = 600
assert w.authorize(600, "BayMarket", "company")["decision"] == "ALLOWED"  # the manager approved going over
print("week budget ok")

from desk_run import kai_all, kai_said, pay_buttons  # noqa: E402

chat = '{\n  "from": "you",\n  "body": "May I pay $2,450? ok?"\n}\n{\n  "from": "kai",\n  "body": "No, hold off \\"for now\\"."\n}'
assert kai_said(chat) == 'No, hold off "for now".'
assert kai_said('{"from": "you", "body": "ok go ahead"}') == ""  # our own words never count as approval
assert pay_buttons(snap) == ["Place order"]
print("chat ok")

from desk_run import PAY_LABEL  # noqa: E402

assert ref_label("- generic [ref=f4e1]:\n", "f4e1") == "generic"  # nameless elements are still found
assert PAY_LABEL.search("Confirm booking") and PAY_LABEL.search("Book now")
assert not PAY_LABEL.search("Confirm cancellation") and not PAY_LABEL.search("Proceed to checkout")
assert Gate().authorize(0, "dentist", "personal")["decision"] == "ALLOWED"  # free bookings pass
print("labels ok")

assert kai_all('[{"from": "you", "body": "ok?", "ts": 1}, {"from": "Kai Lindqvist", "body": "Yes.", "ts": 2}]') == ["Yes."]
print("read_chat ok")

from desk_run import FORBIDDEN  # noqa: E402

for name in ("browser_evaluate", "browser_run_code", "browser_run_code_unsafe", "browser_install"):
    assert FORBIDDEN.search(name), name
for name in ("browser_click", "browser_snapshot", "browser_fill_form", "browser_navigate", "browser_select_option"):
    assert not FORBIDDEN.search(name), name
print("forbidden tools ok")
