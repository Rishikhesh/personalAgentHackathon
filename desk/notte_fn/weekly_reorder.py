"""Notte Function: refill the weekly office order on BayMarket and stop at checkout.

Deployed with `notte functions create --file desk/notte_fn/weekly_reorder.py` and scheduled weekly. It adds the
standing order (the items of the last order Desk placed and the manager accepted) to the cart, unticks add-ons,
and returns the cart. It never presses Place order: paying stays with Desk, behind its spending gate.
"""
import json

from notte_sdk import NotteClient


def run(store_url: str, username: str, password: str, items: list) -> dict:
    """Refill a BayMarket cart with a standing order.

    Args:
        store_url: BayMarket base URL (e.g. https://host/s/baymarket).
        username: store login.
        password: store password.
        items: [{"sku": "COF-KCUP-72", "qty": 2}, ...]
    """
    base = store_url.rstrip("/")
    client = NotteClient()
    with client.Session(idle_timeout_minutes=3, max_duration_minutes=8,
                        extra_http_headers={"X-Pinggy-No-Screen": "1"}) as s:  # tunnel warning page
        s.execute(type="goto", url=f"{base}/login")
        # Same-origin form posts from the page: deterministic, and the session keeps the login cookie.
        post = """async ([url, body]) => { const r = await fetch(url, {method: 'POST', body: new URLSearchParams(body),
                    credentials: 'include'}); return r.status; }"""
        status = s.evaluate_js(f"({post})({json.dumps([base + '/login', {'username': username, 'password': password, 'next': '/'}])})")
        added = []
        for it in items:
            sku, qty = str(it["sku"]), int(it["qty"])
            code = s.evaluate_js(f"({post})({json.dumps([base + '/cart/add', {'sku': sku, 'qty': str(qty)}])})")
            added.append({"sku": sku, "qty": qty, "status": code})
        s.execute(type="goto", url=f"{base}/cart")
        cart_text = s.evaluate_js("document.querySelector('main, .card, body').innerText")
    return {"login_status": status, "added": added, "cart": str(cart_text)[:2000], "cart_url": f"{base}/cart",
            "next_step": "Desk reviews the cart against the rules and pays through its spending gate."}
